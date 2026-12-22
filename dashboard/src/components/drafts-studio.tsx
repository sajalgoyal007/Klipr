"use client";

import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  ArrowUpRight,
  Check,
  Clapperboard,
  Clock3,
  ExternalLink,
  Eye,
  Heart,
  LayoutGrid,
  MessageCircle,
  Pencil,
  RefreshCw,
  Send,
  Table2,
  Trash2,
  X,
} from "lucide-react";
import { Button, DraftStatusChip, EmptyState, Toggle } from "@/components/ui";
import { cn, formatNumber, truncate, youtubeWatchUrl } from "@/lib/utils";
import type { Draft, DraftStatus, ViralIdea } from "@/lib/types";

type ViewMode = "grid" | "table";
type Filter = "all" | "review" | "posted" | "rejected";

interface DraftActionOptions { confirmReviewPublish?: boolean }

interface DraftsStudioProps {
  drafts: Draft[];
  ideasById: Record<number, ViralIdea>;
  busyKeys: Set<string>;
  youtubeConnected: boolean;
  nowISO: string;
  onSave: (id: number, patch: { title?: string; tags?: string[] }) => Promise<void>;
  onAction: (id: number, action: "approve" | "post_now" | "reject" | "restore", options?: DraftActionOptions) => Promise<void>;
  onRefreshViews: () => void;
  onOpenConnections: () => void;
  telemetryById: Record<number, { writer?: string; reviewer?: string; qa?: number | string; reason?: string | null }>;
}

const INTERNAL_TAGS = new Set(["v2", "cinematic_story", "review_required"]);

function publicTags(tags: string[] | null | undefined): string[] {
  return (tags ?? []).filter((raw) => {
    const tag = String(raw ?? "").trim().replace(/^#/, "");
    const norm = tag.toLowerCase();
    return Boolean(tag) && !INTERNAL_TAGS.has(norm) && !norm.startsWith("pipeline:") && !norm.startsWith("mode:");
  });
}

function useDraftEditor(draft: Draft, onSave: DraftsStudioProps["onSave"]) {
  const [title, setTitle] = useState(draft.title);
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => { if (!editing) setTitle(draft.title); }, [draft.title, editing]);

  async function saveTitle() {
    if (title.trim() && title !== draft.title) {
      setSaving(true);
      try { await onSave(draft.id, { title: title.trim() }); } finally { setSaving(false); }
    }
    setEditing(false);
  }

  return { title, setTitle, editing, setEditing, saving, saveTitle };
}

function resolveVideoUrl(videoUrl: string | null): string | null {
  if (!videoUrl) return null;
  if (/^https?:\/\//i.test(videoUrl)) return videoUrl;
  const path = videoUrl.startsWith("/") ? videoUrl : `/${videoUrl}`;
  return `${process.env.NEXT_PUBLIC_ENGINE_URL ?? "http://127.0.0.1:8000"}${path}`;
}

function metaValue(draft: Draft, key: string): string | undefined {
  const meta = (draft.metadata ?? {}) as Record<string, unknown>;
  const v = meta[key];
  if (typeof v === "string" && v.trim()) return v;
  if (typeof v === "number" && Number.isFinite(v)) return String(v);
  return undefined;
}

function isReviewOnly(draft: Draft): boolean {
  const meta = (draft.metadata ?? {}) as Record<string, unknown>;
  return draft.status === "review" || meta.review_required === true || String(meta.review_required).toLowerCase() === "true";
}

function formatSeconds(value: unknown): string | null {
  const n = typeof value === "number" ? value : typeof value === "string" ? Number(value) : NaN;
  if (!Number.isFinite(n) || n <= 0) return null;
  return `${Math.round(n)}s`;
}

function formatMb(value: unknown): string | null {
  const n = typeof value === "number" ? value : typeof value === "string" ? Number(value) : NaN;
  if (!Number.isFinite(n) || n <= 0) return null;
  return `${n.toFixed(1)} MB`;
}

function metaLine(draft: Draft, qa: string | undefined): string {
  const parts: string[] = [];
  if (qa && qa !== "-") parts.push(`QA ${qa}`);
  const secs = formatSeconds(metaValue(draft, "duration_seconds") ?? (draft.metadata as any)?.duration_seconds);
  if (secs) parts.push(secs);
  const mb = formatMb(metaValue(draft, "file_size_mb") ?? (draft.metadata as any)?.file_size_mb);
  if (mb) parts.push(mb);
  if (parts.length === 0) {
    // Legacy draft (no V2 telemetry fields)
    const hasV2 = Boolean(metaValue(draft, "reviewer_model") || metaValue(draft, "writer_model") || metaValue(draft, "qa_score"));
    return hasV2 ? "V2 draft" : "Legacy draft";
  }
  return parts.join(" · ");
}

function Drawer({ open, title, onClose, children }: { open: boolean; title: string; onClose: () => void; children: ReactNode }) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-[70]">
      <button aria-label="Close details" className="absolute inset-0 bg-black/55 backdrop-blur-[2px]" onClick={onClose} />
      <aside className="absolute inset-y-0 right-0 flex w-full max-w-[560px] flex-col border-l border-white/[0.07] bg-[#0A0A0B] shadow-2xl">
        <div className="flex items-center justify-between gap-4 border-b border-white/[0.07] px-5 py-4">
          <div className="min-w-0">
            <p className="text-[11px] font-medium uppercase tracking-[0.14em] text-white/35">Draft details</p>
            <h2 className="mt-1 truncate text-[15px] font-semibold text-white">{title}</h2>
          </div>
          <button onClick={onClose} className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-white/[0.07] bg-white/[0.03] text-white/60 hover:text-white">
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="flex-1 overflow-y-auto px-5 py-5">{children}</div>
      </aside>
    </div>
  );
}

function PreviewModal({ src, title, onClose }: { src: string; title: string; onClose: () => void }) {
  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/85 p-4 backdrop-blur-md" role="dialog" aria-modal="true">
      <div className="w-full max-w-[420px]">
        <div className="mb-3 flex items-center justify-between gap-3">
          <p className="truncate text-[13px] font-medium text-white/80">{title}</p>
          <button onClick={onClose} className="rounded-lg border border-white/10 bg-white/5 px-2.5 py-1.5 text-[11px] text-white/70 hover:text-white">Close</button>
        </div>
        <div className="overflow-hidden rounded-2xl border border-white/10 bg-black">
          <video src={src} controls autoPlay playsInline className="aspect-[9/16] w-full bg-black object-contain" />
        </div>
      </div>
    </div>
  );
}

function Card({
  draft,
  idea,
  busyKeys,
  youtubeConnected,
  telemetry,
  onSave,
  onAction,
  onRefreshViews,
}: {
  draft: Draft;
  idea?: ViralIdea;
  busyKeys: Set<string>;
  youtubeConnected: boolean;
  telemetry?: DraftsStudioProps["telemetryById"][number];
  onSave: DraftsStudioProps["onSave"];
  onAction: DraftsStudioProps["onAction"];
  onRefreshViews: () => void;
}) {
  const editor = useDraftEditor(draft, onSave);
  const [preview, setPreview] = useState(false);
  const [details, setDetails] = useState(false);
  const meta = (draft.metadata ?? {}) as Record<string, unknown>;
  const videoUrl = resolveVideoUrl(draft.video_url);
  const isPosted = draft.status === "posted";
  const isRejected = draft.status === "rejected";
  const reviewOnly = isReviewOnly(draft);
  const qa = telemetry?.qa != null ? String(telemetry.qa) : (metaValue(draft, "qa_score") ?? undefined);
  const tags = publicTags(draft.tags);
  const yt = youtubeWatchUrl(draft.youtube_video_id);
  const postBusy = busyKeys.has(`draft-${draft.id}-post_now`);
  const rejectBusy = busyKeys.has(`draft-${draft.id}-reject`);
  const restoreBusy = busyKeys.has(`draft-${draft.id}-restore`);
  const reason = telemetry?.reason ?? (typeof meta.reject_reason === "string" ? meta.reject_reason : null);

  return (
    <>
      <article
        onMouseMove={(e) => {
          const rect = e.currentTarget.getBoundingClientRect();
          e.currentTarget.style.setProperty("--mx", `${e.clientX - rect.left}px`);
          e.currentTarget.style.setProperty("--my", `${e.clientY - rect.top}px`);
        }}
        className="spotlight-card group flex h-full flex-col overflow-hidden rounded-2xl border border-white/[0.07] bg-[#111114] transition-colors hover:border-white/[0.14]"
      >
        <div className="relative aspect-[9/16] w-full overflow-hidden bg-black">
          {videoUrl ? (
            <video
              src={`${videoUrl}#t=0.1`}
              preload="metadata"
              muted
              playsInline
              className="h-full w-full object-cover"
              onClick={() => setPreview(true)}
            />
          ) : (
            <div className="flex h-full w-full items-center justify-center bg-[#0d0d10]">
              <Clapperboard className="h-8 w-8 text-white/10" />
            </div>
          )}
          <div className="pointer-events-none absolute inset-x-0 top-0 flex items-start justify-between gap-2 p-3">
            <DraftStatusChip status={draft.status} />
            {isPosted ? (
              <span className="inline-flex items-center gap-1 rounded-full border border-black/20 bg-black/55 px-2 py-1 text-[10px] font-medium text-white/90 backdrop-blur-sm tabular-nums">
                <Eye className="h-3 w-3" /> {formatNumber(Number(draft.views ?? 0))}
              </span>
            ) : <span />}
          </div>
          {videoUrl ? (
            <button
              type="button"
              onClick={() => setPreview(true)}
              className="absolute inset-x-0 bottom-0 flex items-end justify-center bg-gradient-to-t from-black/70 via-black/10 to-transparent p-4 pt-16 opacity-0 transition-opacity group-hover:opacity-100"
            >
              <span className="rounded-full border border-white/15 bg-black/50 px-3 py-1.5 text-[11px] font-medium text-white backdrop-blur-sm">Preview</span>
            </button>
          ) : null}
        </div>

        <div className="flex min-h-[168px] flex-1 flex-col justify-between p-4">
          <div>
            <div className="flex items-start gap-2">
              {editor.editing ? (
                <div className="flex min-w-0 flex-1 items-center gap-2">
                  <input
                    value={editor.title}
                    onChange={(e) => editor.setTitle(e.target.value)}
                    className="min-w-0 flex-1 rounded-md border border-white/[0.12] bg-white/[0.04] px-2 py-1.5 text-[13px] text-white outline-none focus:border-[#FF6B2C]/50"
                    autoFocus
                    onKeyDown={(e) => { if (e.key === "Enter") void editor.saveTitle(); if (e.key === "Escape") editor.setEditing(false); }}
                  />
                  <button onClick={() => void editor.saveTitle()} className="inline-flex h-7 w-7 items-center justify-center rounded-md bg-[#FF6B2C] text-[#0A0A0B]"><Check className="h-3.5 w-3.5" /></button>
                </div>
              ) : (
                <>
                  <h3 className="line-clamp-2 min-w-0 flex-1 text-[14px] font-semibold leading-snug text-white/92" title={draft.title}>{draft.title}</h3>
                  <button
                    type="button"
                    onClick={() => editor.setEditing(true)}
                    className="mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-white/0 transition hover:bg-white/[0.05] hover:text-white/70 group-hover:text-white/35"
                    aria-label="Edit title"
                    title="Edit title"
                  >
                    <Pencil className="h-3.5 w-3.5" />
                  </button>
                </>
              )}
            </div>
            <p className="mt-2 text-[11px] text-white/40 tabular-nums">{metaLine(draft, qa)}</p>

            {isPosted ? (
              <div className="mt-3 grid grid-cols-3 gap-2 rounded-lg border border-white/[0.06] bg-white/[0.02] px-3 py-2">
                <div><p className="text-[10px] text-white/35">Views</p><p className="mt-0.5 text-[13px] font-medium text-white tabular-nums">{formatNumber(Number(draft.views ?? 0))}</p></div>
                <div><p className="text-[10px] text-white/35">Likes</p><p className="mt-0.5 text-[13px] font-medium text-white tabular-nums">{formatNumber(Number(draft.likes ?? 0))}</p></div>
                <div><p className="text-[10px] text-white/35">Comments</p><p className="mt-0.5 text-[13px] font-medium text-white tabular-nums">{formatNumber(Number(draft.comments ?? 0))}</p></div>
              </div>
            ) : null}
          </div>

          <div className="mt-4 flex items-center gap-2">
            {isPosted && yt ? (
              <a href={yt} target="_blank" rel="noreferrer" className="inline-flex h-9 flex-1 items-center justify-center gap-2 rounded-lg bg-[#FF6B2C] px-3 text-[12px] font-semibold text-[#0A0A0B] hover:bg-[#ff7d47]">
                Open on YouTube <ArrowUpRight className="h-3.5 w-3.5" />
              </a>
            ) : !isPosted ? (
              <button
                type="button"
                disabled={postBusy}
                onClick={() => {
                  const message = reviewOnly
                    ? "Publish this review-only Short to YouTube now?"
                    : "Publish this Short to YouTube right now?";
                  if (!window.confirm(message)) return;
                  void onAction(draft.id, "post_now", reviewOnly ? { confirmReviewPublish: true } : undefined);
                }}
                className="inline-flex h-9 flex-1 items-center justify-center gap-2 rounded-lg bg-[#FF6B2C] px-3 text-[12px] font-semibold text-[#0A0A0B] hover:bg-[#ff7d47] disabled:opacity-50"
              >
                <Send className="h-3.5 w-3.5" /> {postBusy ? "Posting..." : "Post Now"}
              </button>
            ) : (
              <div className="flex-1" />
            )}
            <button
              type="button"
              onClick={() => setDetails(true)}
              className="inline-flex h-9 items-center justify-center rounded-lg border border-white/[0.07] bg-white/[0.02] px-3 text-[12px] font-medium text-white/72 hover:bg-white/[0.05] hover:text-white"
            >
              Details
            </button>
          </div>
        </div>
      </article>

      {preview && videoUrl ? <PreviewModal src={videoUrl} title={draft.title} onClose={() => setPreview(false)} /> : null}

      <Drawer open={details} title={draft.title} onClose={() => setDetails(false)}>
        <div className="space-y-5">
          <div className="grid grid-cols-2 gap-3 text-[12px]">
            <div className="rounded-xl border border-white/[0.07] bg-white/[0.02] p-3">
              <p className="text-[10px] uppercase tracking-[0.12em] text-white/35">Status</p>
              <div className="mt-2"><DraftStatusChip status={draft.status} /></div>
            </div>
            <div className="rounded-xl border border-white/[0.07] bg-white/[0.02] p-3">
              <p className="text-[10px] uppercase tracking-[0.12em] text-white/35">Metadata</p>
              <p className="mt-2 text-white/75 tabular-nums">{metaLine(draft, qa)}</p>
            </div>
          </div>

          <div>
            <p className="text-[10px] font-medium uppercase tracking-[0.12em] text-white/35">Model metadata</p>
            <div className="mt-2 flex flex-wrap gap-2">
              {[
                ["Writer", telemetry?.writer ?? metaValue(draft, "writer_model") ?? "—"],
                ["Reviewer", telemetry?.reviewer ?? metaValue(draft, "reviewer_model") ?? "—"],
                ["Alignment", metaValue(draft, "alignment_tier") ?? (metaValue(draft, "alignment_score") ? `${metaValue(draft, "alignment_score")}/30` : "—")],
              ].map(([k, v]) => (
                <span key={k} className="inline-flex items-center gap-2 rounded-lg border border-white/[0.07] bg-white/[0.02] px-2.5 py-1.5 text-[11px] text-white/65">
                  <span className="text-white/35">{k}</span><span className="font-medium text-white/80">{v}</span>
                </span>
              ))}
            </div>
          </div>

          <div>
            <p className="text-[10px] font-medium uppercase tracking-[0.12em] text-white/35">Public tags</p>
            <div className="mt-2 flex flex-wrap gap-1.5">
              {tags.length ? tags.map((tag) => <span key={tag} className="rounded-md border border-white/[0.07] bg-white/[0.03] px-2 py-1 text-[11px] text-white/60">#{tag}</span>) : <span className="text-[12px] text-white/30">No public tags.</span>}
            </div>
          </div>

          <div>
            <p className="text-[10px] font-medium uppercase tracking-[0.12em] text-white/35">Spoken script</p>
            <div className="mt-2 rounded-xl border border-white/[0.07] bg-white/[0.02] p-4">
              <p className="whitespace-pre-wrap text-[13px] leading-7 text-white/72">{draft.script?.trim() || "No script stored for this draft."}</p>
            </div>
          </div>

          {reason ? (
            <div className="rounded-xl border border-red-400/15 bg-red-500/[0.05] p-4">
              <p className="text-[10px] font-medium uppercase tracking-[0.12em] text-red-200/50">Review / block reason</p>
              <p className="mt-2 text-[12px] leading-relaxed text-red-100/75">{reason}</p>
            </div>
          ) : null}

          <div className="flex flex-wrap items-center gap-2 border-t border-white/[0.07] pt-4">
            {isPosted ? (
              <button type="button" onClick={onRefreshViews} className="inline-flex h-9 items-center gap-2 rounded-lg border border-white/[0.07] bg-white/[0.02] px-3 text-[12px] font-medium text-white/75 hover:bg-white/[0.05]">
                <RefreshCw className="h-3.5 w-3.5" /> Refresh Views
              </button>
            ) : null}
            {yt ? (
              <a href={yt} target="_blank" rel="noreferrer" className="inline-flex h-9 items-center gap-2 rounded-lg border border-white/[0.07] bg-white/[0.02] px-3 text-[12px] font-medium text-white/75 hover:bg-white/[0.05]">
                <ExternalLink className="h-3.5 w-3.5" /> Open on YouTube
              </a>
            ) : null}
            <div className="ml-auto" />
            {isRejected ? (
              <button type="button" disabled={restoreBusy} onClick={() => void onAction(draft.id, "restore")} className="inline-flex h-9 items-center gap-2 rounded-lg border border-white/[0.07] bg-white/[0.02] px-3 text-[12px] font-medium text-white/75 hover:bg-white/[0.05] disabled:opacity-50">
                Restore
              </button>
            ) : (
              <button type="button" disabled={rejectBusy} onClick={() => { const ok = window.confirm("Reject this draft? It will be moved out of the active queue."); if (ok) void onAction(draft.id, "reject"); }} className="inline-flex h-9 items-center gap-2 rounded-lg border border-red-400/15 bg-red-500/[0.06] px-3 text-[12px] font-medium text-red-200/85 hover:bg-red-500/[0.1] disabled:opacity-50">
                <Trash2 className="h-3.5 w-3.5" /> Reject
              </button>
            )}
          </div>
        </div>
      </Drawer>
    </>
  );
}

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
}: DraftsStudioProps) {
  const [view, setView] = useState<ViewMode>("grid");
  const [filter, setFilter] = useState<Filter>("all");

  const counts = useMemo(() => {
    const by = (status: DraftStatus) => drafts.filter((d) => d.status === status).length;
    const postedCount = by("posted");
    const reviewCount = drafts.filter((d) => ["review", "waiting_ok", "approved", "scheduled"].includes(d.status)).length;
    const rejected = by("rejected");
    return { all: drafts.length - rejected, review: reviewCount, posted: postedCount, rejected };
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

  const filterPills: Array<{ id: Filter; label: string; count: number }> = [
    { id: "all", label: "All", count: counts.all },
    { id: "review", label: "Review", count: counts.review },
    { id: "posted", label: "Posted", count: counts.posted },
    { id: "rejected", label: `Rejected (${counts.rejected})`, count: counts.rejected },
  ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex flex-wrap items-center gap-2">
          {filterPills.map((p) => {
            const active = filter === p.id;
            return (
              <button
                key={p.id}
                type="button"
                onClick={() => setFilter(p.id)}
                className={cn(
                  "inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-[12px] font-medium transition",
                  active ? "border-white/[0.14] bg-white/[0.08] text-white" : "border-white/[0.07] bg-transparent text-white/45 hover:text-white/75",
                )}
              >
                <span>{p.label}</span>
                {p.id !== "rejected" ? <span className={cn("tabular-nums text-[11px]", active ? "text-white/55" : "text-white/25")}>{p.count}</span> : null}
              </button>
            );
          })}
        </div>

        <div className="ml-auto flex items-center gap-2">
          {!youtubeConnected ? (
            <button onClick={onOpenConnections} className="text-[11px] text-amber-200/70 underline decoration-amber-200/20 underline-offset-4 hover:text-amber-200">Connect YouTube</button>
          ) : null}
          <div className="inline-flex rounded-lg border border-white/[0.07] bg-white/[0.02] p-0.5">
            <button type="button" onClick={() => setView("grid")} className={cn("inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-[11px] font-medium transition", view === "grid" ? "bg-white/[0.08] text-white" : "text-white/40 hover:text-white/70")}>
              <LayoutGrid className="h-3.5 w-3.5" /> Grid
            </button>
            <button type="button" onClick={() => setView("table")} className={cn("inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-[11px] font-medium transition", view === "table" ? "bg-white/[0.08] text-white" : "text-white/40 hover:text-white/70")}>
              <Table2 className="h-3.5 w-3.5" /> Table
            </button>
          </div>
        </div>
      </div>

      {visible.length === 0 ? (
        <EmptyState icon={<Clapperboard className="h-6 w-6" />} title="No drafts in this view" description="Rendered drafts appear here. Use filters to switch between review, posted, and archived work." />
      ) : view === "grid" ? (
        <div className="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          {visible.map((draft) => (
            <Card
              key={draft.id}
              draft={draft}
              idea={draft.idea_id ? ideasById[draft.idea_id] : undefined}
              busyKeys={busyKeys}
              youtubeConnected={youtubeConnected}
              telemetry={telemetryById[draft.id]}
              onSave={onSave}
              onAction={onAction}
              onRefreshViews={onRefreshViews}
            />
          ))}
        </div>
      ) : (
        <div className="overflow-x-auto rounded-2xl border border-white/[0.07] bg-[#111114]">
          <table className="min-w-full text-left text-[12px]">
            <thead className="border-b border-white/[0.07] bg-white/[0.02] text-[11px] text-white/40">
              <tr>
                <th className="px-4 py-3 font-medium">Title</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium">QA / Meta</th>
                <th className="px-4 py-3 font-medium">Views</th>
                <th className="px-4 py-3 font-medium">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.05]">
              {visible.map((draft) => {
                const t = telemetryById[draft.id];
                const qa = t?.qa != null ? String(t.qa) : metaValue(draft, "qa_score");
                const yt = youtubeWatchUrl(draft.youtube_video_id);
                return (
                  <tr key={draft.id} className="hover:bg-white/[0.02]">
                    <td className="px-4 py-3">
                      <p className="font-medium text-white/85">{truncate(draft.title, 58)}</p>
                      <p className="mt-0.5 text-[10px] text-white/30">#{draft.id}{draft.idea_id ? ` · idea ${draft.idea_id}` : ""}</p>
                    </td>
                    <td className="px-4 py-3"><DraftStatusChip status={draft.status} /></td>
                    <td className="px-4 py-3 text-white/45 tabular-nums">{metaLine(draft, qa)}</td>
                    <td className="px-4 py-3 text-white/55 tabular-nums">{draft.status === "posted" ? formatNumber(Number(draft.views ?? 0)) : "—"}</td>
                    <td className="px-4 py-3">
                      <div className="flex flex-wrap gap-2">
                        {draft.status === "rejected" ? (
                          <Button variant="ghost" loading={busyKeys.has(`draft-${draft.id}-restore`)} onClick={() => void onAction(draft.id, "restore")}>Restore</Button>
                        ) : draft.status !== "posted" ? (
                          <Button variant="primary" loading={busyKeys.has(`draft-${draft.id}-post_now`)} onClick={() => { const reviewOnly = isReviewOnly(draft); const ok = window.confirm(reviewOnly ? "Publish this review-only Short to YouTube now?" : "Post this Short to YouTube now?"); if (!ok) return; void onAction(draft.id, "post_now", reviewOnly ? { confirmReviewPublish: true } : undefined); }}>Post Now</Button>
                        ) : yt ? (
                          <a href={yt} target="_blank" rel="noreferrer" className="btn-ghost">Open <ArrowUpRight className="h-3.5 w-3.5" /></a>
                        ) : null}
                        {draft.status !== "rejected" && draft.status !== "posted" ? <Button variant="ghost" loading={busyKeys.has(`draft-${draft.id}-reject`)} onClick={() => { if (window.confirm("Reject this draft?")) void onAction(draft.id, "reject"); }}>Reject</Button> : null}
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
  );
}
