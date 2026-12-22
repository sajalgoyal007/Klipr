"use client";

import { useEffect, useMemo, useState } from "react";
import {
  ArrowUpRight,
  Check,
  Clapperboard,
  Clock3,
  Eye,
  Film,
  Hash,
  Heart,
  Loader2,
  MessageCircle,
  Play,
  RefreshCw,
  Send,
  ShieldAlert,
  Sparkles,
  Table2,
  X,
} from "lucide-react";
import {
  Button,
  DraftStatusChip,
  EmptyState,
  PageHeading,
  VelocityBadge,
} from "@/components/ui";
import { Tilt3DCard, KineticCounter } from "./studio-motion";
import { cn, formatNumber, parseTags, truncate, youtubeWatchUrl } from "@/lib/utils";
import type { Draft, DraftStatus, ViralIdea } from "@/lib/types";

type DraftAction = "approve" | "post_now" | "reject" | "restore";
type ViewMode = "pipeline" | "library";
type DraftActionOptions = { confirmReviewPublish?: boolean };

interface DraftsStudioProps {
  drafts: Draft[];
  ideasById: Record<number, ViralIdea>;
  busyKeys: Set<string>;
  youtubeConnected: boolean;
  nowISO: string;
  onSave: (id: number, patch: { title?: string; tags?: string[] }) => Promise<void>;
  onAction: (id: number, action: DraftAction, options?: DraftActionOptions) => Promise<void>;
  onRefreshViews: () => void;
  onOpenConnections: () => void;
  telemetryById: Record<number, { writer?: string; reviewer?: string; qa?: number | string; reason?: string | null }>;
}

const INTERNAL_TAGS = new Set(["v2", "cinematic_story", "review_required"]);

/** Public tags only: strip V2 provenance/internal metadata from every display path. */
function publicTags(tags: string[]): string[] {
  return (tags ?? []).filter((raw) => {
    const lower = String(raw).trim().toLowerCase();
    if (!lower) return false;
    if (INTERNAL_TAGS.has(lower)) return false;
    if (lower.startsWith("v2:") || lower.startsWith("v2:metadata=")) return false;
    return true;
  });
}

function shotCount(script: string | null): number {
  const match = script?.match(/\[SCENE[^\]]*\]/g);
  return match ? match.length : 0;
}

function EditableTitle({ value, onCommit }: { value: string; onCommit: (next: string) => void }) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);

  return (
    <input
      value={draft}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => {
        const next = draft.trim();
        if (next && next !== value) onCommit(next);
        else setDraft(value);
      }}
      onKeyDown={(event) => {
        if (event.key === "Enter") event.currentTarget.blur();
        if (event.key === "Escape") {
          setDraft(value);
          event.currentTarget.blur();
        }
      }}
      maxLength={100}
      aria-label="Draft title"
      className="w-full rounded-lg border border-transparent bg-transparent px-2 py-1.5 text-[13px] font-semibold leading-snug tracking-[-0.01em] text-white/90 outline-none transition hover:border-white/[0.08] hover:bg-white/[0.02] focus:border-cyan-300/35 focus:bg-black/30 focus:ring-2 focus:ring-cyan-300/10"
    />
  );
}

function EditableTags({ value, onCommit }: { value: string[]; onCommit: (next: string[]) => void }) {
  const initial = publicTags(value).join(", ");
  const [draft, setDraft] = useState(initial);
  useEffect(() => setDraft(initial), [initial]);

  return (
    <div className="relative">
      <Hash className="pointer-events-none absolute left-2.5 top-1/2 h-3 w-3 -translate-y-1/2 text-white/20" />
      <input
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        onBlur={() => {
          const next = parseTags(draft);
          if (next.join(",") !== publicTags(value).join(",")) onCommit(next);
          setDraft(next.join(", "));
        }}
        placeholder="public tags, comma, separated"
        aria-label="Public YouTube tags"
        className="w-full rounded-lg border border-transparent bg-transparent py-1.5 pl-8 pr-2 text-[11px] text-white/45 outline-none transition hover:border-white/[0.08] hover:bg-white/[0.02] focus:border-cyan-300/35 focus:bg-black/30 focus:ring-2 focus:ring-cyan-300/10"
      />
    </div>
  );
}

function TelemetryPills({
  draft,
  telemetry,
}: {
  draft: Draft;
  telemetry: { writer?: string; reviewer?: string; qa?: number | string } | undefined;
}) {
  const meta = (draft.metadata ?? {}) as Record<string, unknown>;
  const metaNum = (key: string) => {
    const value = meta[key];
    return typeof value === "number" || typeof value === "string" ? String(value) : null;
  };
  const writer = telemetry?.writer ?? metaNum("writer_model") ?? "—";
  const reviewer = telemetry?.reviewer ?? metaNum("reviewer_model") ?? "—";
  const qa = telemetry?.qa ?? metaNum("qa_score") ?? "—";
  const duration = metaNum("duration_seconds") ?? metaNum("duration") ?? "—";
  const size = metaNum("file_size_bytes") ?? metaNum("size_bytes");
  const sizeMb = size && Number.isFinite(Number(size)) && Number(size) > 0 ? `${(Number(size) / (1024 * 1024)).toFixed(1)} MB` : "—";
  const items: Array<[string, string]> = [
    ["Writer", String(writer)],
    ["Reviewer", String(reviewer)],
    ["QA", String(qa)],
    ["Duration", duration === "—" ? "—" : `${duration}s`],
    ["File", sizeMb],
  ];
  const reported = items.filter(([, value]) => value.trim() && !["—", "null", "undefined", "NaN"].includes(value));
  if (!reported.length) return <p className="text-[10px] text-white/30">Legacy draft (pre-V2 telemetry)</p>;
  return (
    <div className="flex flex-wrap gap-1.5">
      {reported.map(([label, value]) => (
        <span
          key={label}
          className="inline-flex items-center gap-1 rounded-md border border-cyan-300/15 bg-cyan-400/[0.05] px-1.5 py-1 text-[9px] font-semibold text-cyan-100/75"
          title={`${label}: ${value}`}
        >
          <span className="text-cyan-300/45">{label}</span>
          <span className="max-w-[110px] truncate font-mono text-white/75">{value}</span>
        </span>
      ))}
    </div>
  );
}

function InlinePlayer({ draft }: { draft: Draft }) {
  const [open, setOpen] = useState(false);
  if (!draft.video_url) return null;
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="absolute inset-0 z-10 grid place-items-center bg-black/20 opacity-0 transition group-hover/video:opacity-100 focus:opacity-100"
        aria-label={`Play ${draft.title}`}
      >
        <span className="grid h-12 w-12 place-items-center rounded-full border border-white/20 bg-black/55 text-white backdrop-blur-sm">
          <Play className="h-5 w-5 translate-x-[1px] fill-white" />
        </span>
      </button>
      {open ? (
        <div
          className="fixed inset-0 z-50 grid place-items-center bg-black/85 p-4 backdrop-blur-md"
          role="dialog"
          aria-modal="true"
          aria-label={`Playing ${draft.title}`}
          onClick={() => setOpen(false)}
        >
          <div className="flex w-full max-w-[420px] flex-col gap-3" onClick={(e) => e.stopPropagation()}>
            <video
              src={draft.video_url}
              controls
              autoPlay
              playsInline
              className="aspect-[9/16] max-h-[78vh] w-full rounded-2xl border border-white/10 bg-black object-contain"
            />
            <div className="flex items-center justify-between gap-3">
              <p className="truncate text-xs text-white/70">{draft.title}</p>
              <button
                type="button"
                onClick={() => setOpen(false)}
                className="rounded-lg border border-white/10 bg-white/5 px-3 py-1.5 text-[11px] text-white/60"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}

function DraftCard({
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
  telemetry?: { writer?: string; reviewer?: string; qa?: number | string; reason?: string | null };
  onSave: DraftsStudioProps["onSave"];
  onAction: DraftsStudioProps["onAction"];
  onRefreshViews: () => void;
}) {
  const approveBusy = busyKeys.has(`draft-${draft.id}-approve`);
  const postBusy = busyKeys.has(`draft-${draft.id}-post_now`);
  const rejectBusy = busyKeys.has(`draft-${draft.id}-reject`);
  const restoreBusy = busyKeys.has(`draft-${draft.id}-restore`);
  const watchUrl = youtubeWatchUrl(draft.youtube_video_id);
  const shortsUrl = draft.youtube_video_id ? `https://www.youtube.com/shorts/${draft.youtube_video_id}` : null;
  const isPosted = draft.status === "posted";
  const isRejected = draft.status === "rejected";
  const meta = (draft.metadata ?? {}) as Record<string, unknown>;
  const reviewOnly = draft.status === "review" || meta.review_required === true || String(meta.review_required).toLowerCase() === "true";
  const tags = publicTags(draft.tags);
  const privacy = draft.youtube_privacy_status ?? "—";

  return (
    <Tilt3DCard className="panel draft-spatial-card group overflow-hidden">
      <div className="draft-phone-frame group/video relative aspect-[9/16] w-full overflow-hidden bg-black">
        {draft.video_url ? (
          <video
            src={draft.video_url}
            controls
            playsInline
            preload="metadata"
            className="h-full w-full object-cover"
          />
        ) : (
          <div className="flex h-full flex-col items-center justify-center gap-3 text-white/20">
            <div className="grid h-14 w-14 place-items-center rounded-2xl border border-white/10 bg-white/[0.03]">
              <Film className="h-6 w-6" />
            </div>
            <p className="text-xs">Render pending…</p>
          </div>
        )}
        {draft.video_url ? <InlinePlayer draft={draft} /> : null}
        {!draft.video_url ? <div className="pointer-events-none absolute inset-0 shimmer animate-shimmer" /> : null}

        <div className="pointer-events-none absolute inset-x-0 top-0 z-20 flex items-start justify-between gap-2 bg-gradient-to-b from-black/75 via-black/20 to-transparent p-3">
          {!isPosted && Number(idea?.velocity_multiplier) > 0 ? <VelocityBadge value={Number(idea?.velocity_multiplier)} /> : <span />}
          <DraftStatusChip status={draft.status} />
        </div>
      </div>

      <div className="space-y-3 p-4">
        <div>
          <div className="mb-1 flex items-center justify-between">
            <span className="label">Title</span>
            <span className="text-[9px] text-white/20">click to edit</span>
          </div>
          <EditableTitle value={draft.title} onCommit={(title) => onSave(draft.id, { title })} />
        </div>

        <TelemetryPills draft={draft} telemetry={telemetry} />

        <div>
          <span className="label mb-1 block">Public YouTube tags</span>
          <EditableTags value={draft.tags} onCommit={(next) => onSave(draft.id, { tags: next })} />
          <div className="mt-1.5 flex flex-wrap gap-1">
            {tags.length ? (
              tags.slice(0, 8).map((tag) => (
                <span key={tag} className="rounded border border-white/[0.07] bg-white/[0.025] px-1.5 py-0.5 text-[9px] text-white/45">
                  #{tag}
                </span>
              ))
            ) : (
              <span className="text-[9px] text-white/20">No public tags</span>
            )}
            {tags.length > 8 ? <span className="text-[9px] text-white/25">+{tags.length - 8}</span> : null}
          </div>
        </div>

        {isPosted ? (
          <div className="rounded-xl border border-emerald-300/15 bg-emerald-400/[0.05] p-3">
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5 text-[10px] font-semibold text-emerald-200/90">
                <Check className="h-3.5 w-3.5" /> Live on YouTube
              </span>
              {privacy !== "—" ? <span className="rounded-full border border-white/10 bg-black/25 px-2 py-0.5 font-mono text-[9px] text-white/45">
                {privacy}
              </span> : null}
            </div>
            <div className="mt-2 grid grid-cols-3 gap-2 text-center">
              <div>
                <p className="label">Views</p>
                <p className="text-sm font-bold text-white/80"><KineticCounter value={Number(draft.views ?? 0)} /></p>
              </div>
              <div>
                <p className="label">Likes</p>
                <p className="text-sm font-bold text-white/80">{formatNumber(Number(draft.likes ?? 0))}</p>
              </div>
              <div>
                <p className="label">Comments</p>
                <p className="text-sm font-bold text-white/80">{formatNumber(Number(draft.comments ?? 0))}</p>
              </div>
            </div>
            <div className="mt-2 flex items-center gap-2">
              {shortsUrl ? (
                <a href={shortsUrl} target="_blank" rel="noreferrer" className="btn-primary flex-1 py-2 text-[10px]">
                  <ArrowUpRight className="h-3.5 w-3.5" /> Open on YouTube
                </a>
              ) : null}
              <button
                type="button"
                onClick={onRefreshViews}
                disabled={busyKeys.has("metrics-sync")}
                className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-2 text-[10px] text-white/55 transition hover:bg-white/[0.07] disabled:opacity-50"
              >
                <RefreshCw className={cn("h-3 w-3", busyKeys.has("metrics-sync") && "animate-spin")} />
                Refresh Views
              </button>
            </div>
            <p className="mt-2 text-[9px] text-white/25">
              {draft.stats_synced_at ? `Last synced ${new Date(draft.stats_synced_at).toLocaleString()}` : "Stats not synced yet"}
            </p>
          </div>
        ) : null}

        {isRejected && telemetry?.reason ? (
          <details className="rounded-lg border border-red-400/15 bg-red-500/[0.05] px-3 py-2">
            <summary className="cursor-pointer text-[10px] font-semibold text-red-200/80">Rejection reason</summary>
            <p className="mt-1.5 max-h-28 overflow-auto text-[10px] leading-relaxed text-red-100/55">{telemetry.reason}</p>
          </details>
        ) : null}

        {draft.script ? (
          <details className="group/script rounded-lg border border-white/[0.05] bg-white/[0.015] px-3 py-2">
            <summary className="cursor-pointer list-none text-[10px] font-semibold uppercase tracking-[0.14em] text-white/25 transition hover:text-white/55">
              View script {shotCount(draft.script) ? `· ${shotCount(draft.script)} scenes` : ""}
            </summary>
            <p className="mt-2 max-h-36 overflow-auto whitespace-pre-wrap text-[11px] leading-relaxed text-white/45">
              {draft.script}
            </p>
          </details>
        ) : null}

        {!youtubeConnected && !isPosted ? (
          <div className="flex items-center gap-2 text-[10px] text-amber-200/60">
            <ShieldAlert className="h-3 w-3 shrink-0" />
            Connect YouTube before posting.
          </div>
        ) : null}

        {!isPosted ? <div className="grid grid-cols-2 gap-2 pt-1">
          {isRejected ? (
            <Button variant="ghost" className="col-span-2 border-white/10" loading={restoreBusy} onClick={() => onAction(draft.id, "restore")}>
              <Clapperboard className="h-3.5 w-3.5" /> Restore to Studio
            </Button>
          ) : (
            <>
              <Button variant="primary" className="col-span-2 w-full py-2.5" loading={approveBusy} onClick={() => onAction(draft.id, "approve")}>
                <Check className="h-3.5 w-3.5" /> Approve &amp; Schedule
              </Button>
              <Button
                variant="blue"
                loading={postBusy}
                disabled={postBusy}
                onClick={() => {
                  const message = reviewOnly
                    ? "Publish this review-only Short to YouTube now?"
                    : "Publish this Short to YouTube right now?";
                  if (!window.confirm(message)) return;
                  void onAction(draft.id, "post_now", reviewOnly ? { confirmReviewPublish: true } : undefined);
                }}
              >
                <Send className="h-3.5 w-3.5" /> {postBusy ? "Uploading..." : "Post Now"}
              </Button>
              <Button variant="danger" loading={rejectBusy} onClick={() => onAction(draft.id, "reject")}>
                <X className="h-3.5 w-3.5" /> Reject
              </Button>
            </>
          )}
        </div> : null}
      </div>
    </Tilt3DCard>
  );
}

function LibraryTable({
  drafts,
  telemetryById,
  ideasById,
  onAction,
  busyKeys,
}: {
  drafts: Draft[];
  telemetryById: DraftsStudioProps["telemetryById"];
  ideasById: Record<number, ViralIdea>;
  onAction: DraftsStudioProps["onAction"];
  busyKeys: Set<string>;
}) {
  return (
    <div className="panel overflow-x-auto">
      <table className="w-full min-w-[820px] text-left text-[11px]">
        <thead className="border-b border-white/[0.07] bg-black/20 text-[9px] uppercase tracking-[0.14em] text-white/25">
          <tr>
            <th className="px-4 py-3">Draft</th>
            <th className="px-4 py-3">Status</th>
            <th className="px-4 py-3">QA / Telemetry</th>
            <th className="px-4 py-3">Live stats</th>
            <th className="px-4 py-3">Public tags</th>
            <th className="px-4 py-3">Actions</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-white/[0.05]">
          {drafts.map((draft) => {
            const t = telemetryById[draft.id];
            return (
              <tr key={draft.id} className="hover:bg-white/[0.018]">
                <td className="px-4 py-3">
                  <p className="font-semibold text-white/75">{truncate(draft.title, 52)}</p>
                  <p className="mt-0.5 text-[9px] text-white/25">#{draft.id} · idea {draft.idea_id ?? "manual"} · {ideasById[draft.idea_id ?? 0]?.source_type ?? "—"}</p>
                </td>
                <td className="px-4 py-3"><DraftStatusChip status={draft.status} /></td>
                <td className="px-4 py-3">
                  <TelemetryPills draft={draft} telemetry={t} />
                </td>
                <td className="px-4 py-3 text-white/45">
                  {draft.status === "posted" ? (
                    <span className="flex items-center gap-2">
                      <Eye className="h-3 w-3" /> {formatNumber(Number(draft.views ?? 0))}
                      <Heart className="h-3 w-3" /> {formatNumber(Number(draft.likes ?? 0))}
                      <span className="rounded border border-white/10 px-1.5 py-0.5 text-[9px]">{draft.youtube_privacy_status ?? "—"}</span>
                    </span>
                  ) : "—"}
                </td>
                <td className="px-4 py-3 text-white/35">{publicTags(draft.tags).slice(0, 4).map((tag) => `#${tag}`).join(" ") || "—"}</td>
                <td className="px-4 py-3">
                  <div className="flex flex-wrap gap-1.5">
                    {draft.status === "rejected" ? (
                      <Button variant="ghost" loading={busyKeys.has(`draft-${draft.id}-restore`)} onClick={() => onAction(draft.id, "restore")}>Restore</Button>
                    ) : (
                      <>
                        <Button variant="primary" loading={busyKeys.has(`draft-${draft.id}-approve`)} onClick={() => onAction(draft.id, "approve")}>Approve</Button>
                        <Button variant="ghost" onClick={() => onAction(draft.id, "reject")}>Reject</Button>
                      </>
                    )}
                    {youtubeWatchUrl(draft.youtube_video_id) ? (
                      <a href={youtubeWatchUrl(draft.youtube_video_id)!} target="_blank" rel="noreferrer" className="btn-ghost px-2 py-1.5 text-[10px]"><ArrowUpRight className="h-3 w-3" /> YouTube</a>
                    ) : null}
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function DraftsStudio({
  drafts,
  ideasById,
  busyKeys,
  youtubeConnected,
  nowISO,
  onSave,
  onAction,
  onRefreshViews,
  onOpenConnections,
  telemetryById,
}: DraftsStudioProps) {
  const [view, setView] = useState<ViewMode>("pipeline");
  const [showRejected, setShowRejected] = useState(false);

  const counts = useMemo(() => {
    const byStatus = (status: DraftStatus) => drafts.filter((draft) => draft.status === status).length;
    const reviewable = drafts.filter((draft) => draft.status !== "rejected").length;
    const rejected = byStatus("rejected");
    return {
      reviewable,
      rejected,
      posted: byStatus("posted"),
      review: byStatus("review"),
      waiting: byStatus("waiting_ok"),
      scheduled: byStatus("scheduled") + byStatus("approved"),
    };
  }, [drafts]);

  const visible = useMemo(
    () => (showRejected ? drafts : drafts.filter((draft) => draft.status !== "rejected")),
    [drafts, showRejected],
  );

  return (
    <div className="animate-rise">
      <PageHeading
        eyebrow="Unified Screening Room · Drafts & Studio"
        title={<>Every cut, <span className="text-cyan-200/85">one clean view.</span></>}
        description="Inspect review-only V2 renders, their public tags and live YouTube telemetry. Rejected work is archived — never hidden in a misleading total."
        actions={
          <div className="flex flex-wrap items-center gap-2 text-[10px]">
            <span className="rounded-full border border-sky-300/15 bg-sky-400/[0.05] px-2.5 py-1.5 text-sky-100/75"><Sparkles className="mr-1 inline h-3 w-3" />{counts.review} review</span>
            <span className="rounded-full border border-white/[0.07] bg-white/[0.03] px-2.5 py-1.5 text-white/45">{counts.waiting} waiting · {counts.scheduled} scheduled</span>
            <span className="rounded-full border border-emerald-300/15 bg-emerald-400/[0.05] px-2.5 py-1.5 text-emerald-200/75">{counts.posted} posted</span>
          </div>
        }
      />

      <div className="mb-5 flex flex-wrap items-center gap-2">
        <div className="inline-flex rounded-xl border border-white/[0.08] bg-black/25 p-1">
          <button
            type="button"
            onClick={() => setView("pipeline")}
            className={cn("flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[11px] font-semibold transition", view === "pipeline" ? "bg-white/[0.09] text-white" : "text-white/35 hover:text-white/70")}
          >
            <Clapperboard className="h-3.5 w-3.5" /> Pipeline View
          </button>
          <button
            type="button"
            onClick={() => setView("library")}
            className={cn("flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[11px] font-semibold transition", view === "library" ? "bg-white/[0.09] text-white" : "text-white/35 hover:text-white/70")}
          >
            <Table2 className="h-3.5 w-3.5" /> Library Table
          </button>
        </div>

        <button
          type="button"
          onClick={() => setShowRejected((value) => !value)}
          className={cn(
            "inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-[10px] font-semibold transition",
            showRejected
              ? "border-red-400/25 bg-red-500/[0.08] text-red-200"
              : "border-white/[0.07] bg-white/[0.03] text-white/40 hover:text-white/70",
          )}
          title="Rejected drafts are an archive, not part of the active library count"
        >
          <span className={cn("h-1.5 w-1.5 rounded-full", showRejected ? "bg-red-300" : "bg-white/20")} />
          Rejected archive · {counts.rejected}
          <span className="text-white/25">{showRejected ? "hide" : "show"}</span>
        </button>

        <span className="ml-auto text-[10px] text-white/25">
          Showing {visible.length} active/archived · active library {counts.reviewable}
        </span>
      </div>

      {!youtubeConnected ? (
        <div className="mb-6 flex flex-col gap-3 rounded-2xl border border-amber-300/15 bg-amber-300/[0.04] px-4 py-3.5 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-start gap-3">
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
            <div>
              <p className="text-xs font-semibold text-amber-100/90">YouTube is not connected yet</p>
              <p className="mt-0.5 text-[11px] text-amber-100/45">Review renders stay local. Connect OAuth whenever you are ready to publish.</p>
            </div>
          </div>
          <Button variant="ghost" className="shrink-0" onClick={onOpenConnections}>Open Connections <ArrowUpRight className="h-3.5 w-3.5" /></Button>
        </div>
      ) : null}

      {visible.length === 0 ? (
        <EmptyState
          icon={<Clapperboard className="h-6 w-6" />}
          title={drafts.length === 0 ? "No drafts yet" : "No active drafts"}
          description="Rendered review drafts appear here. Rejected work is available from the archive toggle."
        />
      ) : view === "pipeline" ? (
        <div className="grid gap-5 sm:grid-cols-2 xl:grid-cols-3">
          {visible.map((draft) => (
            <DraftCard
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
        <LibraryTable drafts={visible} telemetryById={telemetryById} ideasById={ideasById} onAction={onAction} busyKeys={busyKeys} />
      )}
    </div>
  );
}
