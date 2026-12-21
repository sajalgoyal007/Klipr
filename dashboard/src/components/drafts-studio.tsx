"use client";

import { useEffect, useMemo, useState } from "react";
import {
  ArrowUpRight,
  CalendarClock,
  Check,
  Clapperboard,
  Eye,
  Film,
  Hash,
  Loader2,
  Send,
  ShieldAlert,
  Sparkles,
  Upload,
  X,
} from "lucide-react";
import {
  Button,
  DraftStatusChip,
  EmptyState,
  PageHeading,
  VelocityBadge,
} from "@/components/ui";
import { formatSlotLabel } from "@/lib/schedule";
import { Tilt3DCard, KineticCounter } from "./studio-motion";
import { cn, formatNumber, parseTags, truncate, youtubeWatchUrl } from "@/lib/utils";
import type { Draft, DraftStatus, ViralIdea } from "@/lib/types";

type DraftAction = "approve" | "post_now" | "reject" | "restore";
type Filter = "all" | "waiting_ok" | "scheduled" | "posted" | "rejected";

interface DraftsStudioProps {
  drafts: Draft[];
  ideasById: Record<number, ViralIdea>;
  busyKeys: Set<string>;
  youtubeConnected: boolean;
  nowISO: string;
  onSave: (id: number, patch: { title?: string; tags?: string[] }) => Promise<void>;
  onAction: (id: number, action: DraftAction) => Promise<void>;
  onOpenConnections: () => void;
}

const FILTERS: Array<{ id: Filter; label: string }> = [
  { id: "all", label: "All" },
  { id: "waiting_ok", label: "Waiting OK" },
  { id: "scheduled", label: "Scheduled" },
  { id: "posted", label: "Posted" },
  { id: "rejected", label: "Rejected" },
];

function matchesFilter(status: DraftStatus, filter: Filter): boolean {
  if (filter === "all") return status !== "rejected";
  if (filter === "scheduled") return status === "scheduled" || status === "approved";
  return status === filter;
}

function sameDay(iso: string | null, referenceISO: string): boolean {
  if (!iso) return false;
  const a = new Date(iso);
  const b = new Date(referenceISO);
  return (
    !Number.isNaN(a.getTime()) &&
    !Number.isNaN(b.getTime()) &&
    a.getUTCFullYear() === b.getUTCFullYear() &&
    a.getUTCMonth() === b.getUTCMonth() &&
    a.getUTCDate() === b.getUTCDate()
  );
}

interface PipelineColumn {
  id: string;
  label: string;
  hint: string;
  tone: string;
  dot: string;
  icon: typeof Loader2;
  filter?: Filter;
  items: Array<{ id: string; title: string; meta: string }>;
}

function PipelineCard({
  columns,
  onSelect,
}: {
  columns: PipelineColumn[];
  onSelect: (filter: Filter) => void;
}) {
  return (
    <div className="mb-6 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {columns.map((column) => {
        const Icon = column.icon;
        return (
          <button
            key={column.id}
            type="button"
            onClick={() => column.filter && onSelect(column.filter)}
            className={cn(
              "panel group flex min-h-[150px] flex-col p-3.5 text-left transition",
              column.filter ? "hover:border-white/[0.15]" : "cursor-default",
            )}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <span
                  className={cn(
                    "grid h-6 w-6 place-items-center rounded-lg border",
                    column.tone,
                  )}
                >
                  <Icon className="h-3.5 w-3.5" />
                </span>
                <div>
                  <p className="text-[11px] font-semibold text-white/80">{column.label}</p>
                  <p className="text-[9px] text-white/30">{column.hint}</p>
                </div>
              </div>
              <span className="flex items-center gap-1.5 rounded-full border border-white/[0.07] bg-white/[0.03] px-2 py-0.5 text-[9px] font-bold text-white/45">
                <span className={cn("h-1 w-1 rounded-full", column.dot)} />
                {column.items.length}
              </span>
            </div>

            <div className="mt-3 flex flex-1 flex-col gap-1.5">
              {column.items.length === 0 ? (
                <p className="rounded-lg border border-dashed border-white/[0.06] px-2.5 py-3 text-[10px] text-white/20">
                  Nothing here yet.
                </p>
              ) : (
                column.items.slice(0, 3).map((item) => (
                  <div
                    key={item.id}
                    className="rounded-lg border border-white/[0.05] bg-white/[0.018] px-2.5 py-1.5"
                  >
                    <p className="truncate text-[10px] font-medium text-white/65">
                      {item.title}
                    </p>
                    <p className="truncate text-[9px] text-white/25">{item.meta}</p>
                  </div>
                ))
              )}
              {column.items.length > 3 ? (
                <p className="mt-auto pt-1 text-[9px] text-white/25">
                  +{column.items.length - 3} more
                </p>
              ) : null}
            </div>
          </button>
        );
      })}
    </div>
  );
}

function EditableTitle({
  value,
  onCommit,
}: {
  value: string;
  onCommit: (next: string) => void;
}) {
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
      className="w-full rounded-lg border border-transparent bg-transparent px-2 py-1.5 text-[13px] font-semibold leading-snug tracking-[-0.01em] text-white/90 outline-none transition hover:border-white/[0.08] hover:bg-white/[0.02] focus:border-acid/35 focus:bg-black/30 focus:ring-2 focus:ring-acid/10"
    />
  );
}

function EditableTags({
  value,
  onCommit,
}: {
  value: string[];
  onCommit: (next: string[]) => void;
}) {
  const publicOnly = value.filter((tag) => {
    const lower = tag.trim().toLowerCase();
    return !["v2", "cinematic_story", "review_required"].includes(lower) && !lower.startsWith("v2:") && !lower.startsWith("metadata=");
  });
  const initial = publicOnly.join(", ");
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
          if (next.join(",") !== value.join(",")) onCommit(next);
          setDraft(next.join(", "));
        }}
        placeholder="tags, comma, separated"
        aria-label="Draft tags"
        className="w-full rounded-lg border border-transparent bg-transparent py-1.5 pl-8 pr-2 text-[11px] text-white/45 outline-none transition hover:border-white/[0.08] hover:bg-white/[0.02] focus:border-acid/35 focus:bg-black/30 focus:ring-2 focus:ring-acid/10"
      />
    </div>
  );
}

function DraftCard({
  draft,
  idea,
  busyKeys,
  youtubeConnected,
  onSave,
  onAction,
}: {
  draft: Draft;
  idea?: ViralIdea;
  busyKeys: Set<string>;
  youtubeConnected: boolean;
  onSave: DraftsStudioProps["onSave"];
  onAction: DraftsStudioProps["onAction"];
}) {
  const approveBusy = busyKeys.has(`draft-${draft.id}-approve`);
  const postBusy = busyKeys.has(`draft-${draft.id}-post_now`);
  const rejectBusy = busyKeys.has(`draft-${draft.id}-reject`);
  const restoreBusy = busyKeys.has(`draft-${draft.id}-restore`);
  const watchUrl = youtubeWatchUrl(draft.youtube_video_id);
  const isPosted = draft.status === "posted";
  const isRejected = draft.status === "rejected";
  const storyHook = useMemo(() => {
    const script = (draft.script ?? "").trim();
    if (!script) return "";
    const match = script.match(/^.*?[.!?](?:\s|$)/);
    return truncate((match ? match[0] : script).trim(), 150);
  }, [draft.script]);

  return (
    <Tilt3DCard className="panel draft-spatial-card group overflow-hidden">
      <div className="draft-phone-frame relative aspect-[9/16] w-full overflow-hidden bg-black">
        {draft.video_url ? (
          <video
            src={draft.video_url}
            controls
            playsInline
            preload="metadata"
            className="h-full w-full object-cover"
          >
            Your browser does not support embedded video.
          </video>
        ) : (
          <div className="flex h-full flex-col items-center justify-center gap-3 text-white/20">
            <div className="grid h-14 w-14 place-items-center rounded-2xl border border-white/10 bg-white/[0.03]">
              <Film className="h-6 w-6" />
            </div>
            <p className="text-xs">Render in progress…</p>
          </div>
        )}

        {!draft.video_url ? (
          <div className="pointer-events-none absolute inset-0 shimmer animate-shimmer" />
        ) : null}

        <div className="pointer-events-none absolute inset-x-0 top-0 flex items-start justify-between gap-2 bg-gradient-to-b from-black/75 via-black/20 to-transparent p-3">
          <VelocityBadge value={Number(idea?.velocity_multiplier ?? 0)} />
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

        {storyHook ? (
          <div className="rounded-lg border border-acid/15 bg-acid/[0.04] px-3 py-2">
            <p className="label mb-1 flex items-center gap-1 text-acid/60">
              <Sparkles className="h-2.5 w-2.5" />
              Story hook
            </p>
            <p className="text-[12px] font-semibold leading-snug text-white/75">
              “{storyHook}”
            </p>
          </div>
        ) : null}

        <div className="flex items-start gap-3 rounded-lg border border-white/[0.05] bg-white/[0.018] px-3 py-2">
          <div className="min-w-0 flex-1">
            <p className="label mb-0.5">Source idea</p>
            <p className="truncate text-[11px] text-white/45" title={idea?.title ?? "Manual draft"}>
              {idea ? truncate(idea.title, 46) : "Manual draft"}
            </p>
          </div>
          <div className="shrink-0 border-l border-white/[0.06] pl-3 text-right">
            <p className="label mb-0.5 flex items-center justify-end gap-1">
              <Eye className="h-2.5 w-2.5" /> Views
            </p>
            <p className="text-[11px] font-semibold text-white/60">
              <KineticCounter value={Number(idea?.views ?? 0)} />
            </p>
          </div>
        </div>

        <div>
          <span className="label mb-1 block">Tags</span>
          <EditableTags value={draft.tags} onCommit={(tags) => onSave(draft.id, { tags })} />
        </div>

        {draft.scheduled_for && !isPosted ? (
          <div className="flex items-center gap-2 rounded-lg border border-acid/15 bg-acid/[0.045] px-3 py-2 text-[10px] text-acid/85">
            <CalendarClock className="h-3.5 w-3.5 shrink-0" />
            <span>
              Slot · {formatSlotLabel(draft.scheduled_for)}{" "}
              <span className="text-acid/40">UTC</span>
            </span>
          </div>
        ) : null}

        {isPosted && watchUrl ? (
          <div className="flex items-center gap-2 rounded-lg border border-emerald-300/15 bg-emerald-400/[0.05] px-3 py-2 text-[10px] text-emerald-300/90">
            <Check className="h-3.5 w-3.5 shrink-0" />
            <span>Published · {draft.youtube_video_id}</span>
          </div>
        ) : null}

        {draft.script ? (
          <details className="group/script rounded-lg border border-white/[0.05] bg-white/[0.015] px-3 py-2">
            <summary className="cursor-pointer list-none text-[10px] font-semibold uppercase tracking-[0.14em] text-white/25 transition hover:text-white/55">
              View script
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

        <div className="grid grid-cols-2 gap-2 pt-1">
          {isPosted && watchUrl ? (
            <a
              href={watchUrl}
              target="_blank"
              rel="noreferrer"
              className="btn-primary col-span-2"
            >
              <ArrowUpRight className="h-3.5 w-3.5" />
              View on YouTube
            </a>
          ) : isRejected ? (
            <Button
              variant="ghost"
              className="col-span-2 border-white/10"
              loading={restoreBusy}
              onClick={() => onAction(draft.id, "restore")}
            >
              <Clapperboard className="h-3.5 w-3.5" />
              Restore to Studio
            </Button>
          ) : (
            <>
              <Button
                variant="primary"
                className="col-span-2 w-full py-2.5"
                loading={approveBusy}
                onClick={() => onAction(draft.id, "approve")}
              >
                <Check className="h-3.5 w-3.5" />
                Approve &amp; Schedule
              </Button>
              <Button
                variant="blue"
                loading={postBusy}
                onClick={() => {
                  if (window.confirm("Publish this Short to YouTube right now?")) {
                    void onAction(draft.id, "post_now");
                  }
                }}
              >
                <Send className="h-3.5 w-3.5" />
                Post Now
              </Button>
              <Button
                variant="danger"
                loading={rejectBusy}
                onClick={() => onAction(draft.id, "reject")}
              >
                <X className="h-3.5 w-3.5" />
                Reject
              </Button>
            </>
          )}
        </div>
      </div>
    </Tilt3DCard>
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
  onOpenConnections,
}: DraftsStudioProps) {
  const [filter, setFilter] = useState<Filter>("all");
  const visible = useMemo(
    () => drafts.filter((draft) => matchesFilter(draft.status, filter)),
    [drafts, filter],
  );

  const waiting = drafts.filter((draft) => draft.status === "waiting_ok").length;
  const scheduled = drafts.filter(
    (draft) => draft.status === "scheduled" || draft.status === "approved",
  ).length;
  const posted = drafts.filter((draft) => draft.status === "posted").length;

  const pipeline = useMemo<PipelineColumn[]>(() => {
    const making = Object.values(ideasById)
      .filter((idea) => idea.status === "processing")
      .map((idea) => ({
        id: `idea-${idea.id}`,
        title: idea.title,
        meta: "rendering + QA",
      }));

    const waitingItems = drafts
      .filter((draft) => draft.status === "waiting_ok")
      .map((draft) => ({
        id: `draft-${draft.id}`,
        title: draft.title,
        meta: draft.video_url ? "QA passed · awaiting approval" : "render pending",
      }));

    const scheduledItems = drafts
      .filter((draft) => draft.status === "scheduled" || draft.status === "approved")
      .map((draft) => ({
        id: `draft-${draft.id}`,
        title: draft.title,
        meta: draft.scheduled_for ? "slot locked" : "awaiting slot",
      }));

    const uploadedItems = drafts
      .filter(
        (draft) =>
          draft.status === "posted" &&
          sameDay(draft.scheduled_for ?? draft.created_at, nowISO),
      )
      .map((draft) => ({
        id: `draft-${draft.id}`,
        title: draft.title,
        meta: draft.youtube_video_id ? "live on YouTube" : "posted",
      }));

    return [
      {
        id: "making",
        label: "Making",
        hint: "script → render → QA",
        tone: "border-sky/20 bg-sky/[0.08] text-sky",
        dot: "bg-sky animate-pulseSoft",
        icon: Loader2,
        items: making,
      },
      {
        id: "approval",
        label: "Waiting Approval",
        hint: "QA passed, human check",
        tone: "border-amber-300/20 bg-amber-300/[0.08] text-amber-200",
        dot: "bg-amber-300",
        icon: Clapperboard,
        filter: "waiting_ok",
        items: waitingItems,
      },
      {
        id: "scheduled",
        label: "Scheduled",
        hint: "pinned to a slot",
        tone: "border-acid/20 bg-acid/[0.08] text-acid",
        dot: "bg-acid",
        icon: CalendarClock,
        filter: "scheduled",
        items: scheduledItems,
      },
      {
        id: "uploaded",
        label: "Uploaded Today",
        hint: "posted in the last 24h",
        tone: "border-emerald-300/20 bg-emerald-400/[0.08] text-emerald-300",
        dot: "bg-emerald-300",
        icon: Upload,
        filter: "posted",
        items: uploadedItems,
      },
    ];
  }, [drafts, ideasById, nowISO]);

  return (
    <div className="animate-rise">
      <PageHeading
        eyebrow="Drafts & Studio"
        title={
          <>
            The screening room.
          </>
        }
        description="Your films, from first cut to final upload. Play a render, refine its story, or follow it to YouTube."
        actions={
          <div className="flex items-center gap-2 rounded-xl border border-white/[0.07] bg-white/[0.02] px-3 py-2 text-[10px] text-white/40">
            <span className="font-semibold text-amber-200">{waiting}</span> waiting
            <span className="h-3 w-px bg-white/10" />
            <span className="font-semibold text-acid">{scheduled}</span> scheduled
            <span className="h-3 w-px bg-white/10" />
            <span className="font-semibold text-emerald-300">{posted}</span> posted
          </div>
        }
      />

      <PipelineCard columns={pipeline} onSelect={setFilter} />

      {!youtubeConnected ? (
        <div className="mb-6 flex flex-col gap-3 rounded-2xl border border-amber-300/15 bg-amber-300/[0.04] px-4 py-3.5 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-start gap-3">
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
            <div>
              <p className="text-xs font-semibold text-amber-100/90">
                YouTube is not connected yet
              </p>
              <p className="mt-0.5 text-[11px] leading-relaxed text-amber-100/45">
                Drafts render and schedule fine. Connect OAuth whenever you are ready to publish.
              </p>
            </div>
          </div>
          <Button variant="ghost" className="shrink-0" onClick={onOpenConnections}>
            Open Connections
            <ArrowUpRight className="h-3.5 w-3.5" />
          </Button>
        </div>
      ) : null}

      <div className="mb-5 flex items-center gap-1.5 overflow-x-auto no-scrollbar">
        {FILTERS.map((item) => {
          const count = drafts.filter((draft) => matchesFilter(draft.status, item.id)).length;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => setFilter(item.id)}
              className={cn(
                "flex items-center gap-1.5 whitespace-nowrap rounded-full border px-3 py-1.5 text-[11px] font-semibold transition",
                filter === item.id
                  ? "border-acid/30 bg-acid/10 text-acid"
                  : "border-white/[0.07] bg-white/[0.02] text-white/40 hover:border-white/15 hover:text-white/70",
              )}
            >
              {item.label}
              <span
                className={cn(
                  "rounded-full px-1.5 py-0.5 text-[9px]",
                  filter === item.id ? "bg-acid/15 text-acid" : "bg-white/[0.05] text-white/30",
                )}
              >
                {count}
              </span>
            </button>
          );
        })}
      </div>

      {visible.length === 0 ? (
        <EmptyState
          icon={<Clapperboard className="h-6 w-6" />}
          title={drafts.length === 0 ? "No drafts yet" : "Nothing in this filter"}
          description={
            drafts.length === 0
              ? "The worker produces drafts from queued outliers. Add a channel in Live Viral Radar, or start the Python worker to fill the studio."
              : "Try another status filter or generate a new reel from the Live Viral Radar tab."
          }
        />
      ) : (
        <div className="grid gap-5 sm:grid-cols-2 xl:grid-cols-3">
          {visible.map((draft) => (
            <DraftCard
              key={draft.id}
              draft={draft}
              idea={draft.idea_id ? ideasById[draft.idea_id] : undefined}
              busyKeys={busyKeys}
              youtubeConnected={youtubeConnected}
              onSave={onSave}
              onAction={onAction}
            />
          ))}
        </div>
      )}
    </div>
  );
}
