"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { motion } from "framer-motion";
import { Command } from "cmdk";
import {
  Activity,
  AlertTriangle,
  Bug,
  Clapperboard,
  Command as CommandIcon,
  Eye,
  Film,
  Layers3,
  Radio,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Sparkles,
  Zap,
} from "lucide-react";
import { DraftsStudio } from "@/components/drafts-studio";
import { ViralRadar } from "@/components/viral-radar";
import { BrainController } from "@/components/brain-controller";
import { AutopilotGrid } from "@/components/autopilot-grid";
import { Connections } from "@/components/connections";
import { StudioSpider } from "@/components/StudioSpider";
import {
  AmbientCanvas,
  CountUp,
  ProgressRing,
  ShimmerButton,
} from "@/components/cinema";
import { Toast, Toggle, type ToastKind } from "@/components/ui";
import { apiFetch } from "@/lib/http";
import { cn, truncate } from "@/lib/utils";
import { latestMemory, parseLogTelemetry } from "@/lib/cinema-data";
import type { Draft, Snapshot, VideoMode, ViralIdea } from "@/lib/types";

type Tab = "screening" | "storyDeck" | "pipeline" | "studio";

interface DraftActionResponse {
  draft: Draft;
  scheduled_for?: string;
  published?: { videoId: string; watchUrl: string };
}

interface PublishResponse {
  processed: number;
  posted: number;
  results: Array<{ draftId: number; ok: boolean; error?: string }>;
}

interface ScoutResponse {
  started: boolean;
  niche?: string | null;
}

interface ProduceResponse {
  ok: boolean;
  status?: string;
  idea_id?: number;
  title?: string;
  draft_id?: number;
  publish?: { published?: boolean; watch_url?: string };
}

const ACTION_MESSAGES: Record<string, string> = {
  approve: "Approved. The draft is pinned to the next free slot.",
  post_now: "Published to YouTube.",
  reject: "Draft rejected. It will stay out of the schedule.",
  restore: "Draft restored to the studio.",
};

const TABS: Array<{ id: Tab; label: string; icon: typeof Clapperboard }> = [
  { id: "screening", label: "Screening", icon: Clapperboard },
  { id: "storyDeck", label: "Story Deck", icon: Layers3 },
  { id: "pipeline", label: "Pipeline", icon: Radio },
  { id: "studio", label: "Studio", icon: SlidersHorizontal },
];

function istDateKey(iso: string): string {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date(iso));
  const get = (type: string) => parts.find((p) => p.type === type)?.value ?? "00";
  return `${get("year")}-${get("month")}-${get("day")}`;
}

function ApertureMark() {
  return (
    <span className="relative grid h-8 w-8 shrink-0 place-items-center rounded-full border border-white/[0.14] bg-white/[0.04] shadow-[inset_0_1px_0_rgba(255,255,255,0.14)]">
      <svg viewBox="0 0 24 24" className="h-4 w-4 text-amber-200" fill="none" stroke="currentColor" strokeWidth="1.6">
        <circle cx="12" cy="12" r="9" />
        <path d="M12 3l4.5 7.8M20.8 8.2l-8.8 0M16.5 19.8L12 12M3.2 15.8l8.8 0M7.5 4.2L12 12" />
        <circle cx="12" cy="12" r="2.2" fill="currentColor" stroke="none" />
      </svg>
    </span>
  );
}

function PulsePill({ label, children, accent }: { label: string; children: React.ReactNode; accent?: string }) {
  return (
    <div className="glass-pill flex shrink-0 items-center gap-2.5 rounded-full px-3.5 py-2">
      <span className={cn("h-1.5 w-1.5 rounded-full", accent ?? "bg-solar/80 shadow-[0_0_8px_rgba(245,158,11,0.7)]")} />
      <span className="flex items-baseline gap-1.5">
        <span className="text-[14px] font-semibold tracking-tight text-white tabular-nums">{children}</span>
        <span className="font-mono text-[9px] uppercase tracking-[0.14em] text-white/40">{label}</span>
      </span>
    </div>
  );
}

function CommandPalette({
  open,
  onOpenChange,
  snapshot,
  onNavigate,
  onSync,
  onProduce,
  onToggleAutoPublish,
  onScout,
  onFocusDraft,
  onFocusStory,
  spiderEnabled,
  onToggleSpider,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  snapshot: Snapshot;
  onNavigate: (tab: Tab) => void;
  onSync: () => void;
  onProduce: () => void;
  onToggleAutoPublish: () => void;
  onScout: () => void;
  onFocusDraft: (id: number) => void;
  onFocusStory: (id: number) => void;
  spiderEnabled: boolean;
  onToggleSpider: () => void;
}) {
  const activeDrafts = useMemo(() => snapshot.drafts.filter((d) => d.status !== "rejected").slice(0, 30), [snapshot.drafts]);
  const queuedIdeas = useMemo(() => snapshot.ideas.filter((i) => i.status === "queued").slice(0, 25), [snapshot.ideas]);

  return (
    <Command.Dialog
      open={open}
      onOpenChange={onOpenChange}
      label="klipr command palette"
      overlayClassName="cmdk-overlay"
      contentClassName="cmdk-content"
    >
      <Command className="cmdk-root">
        <div className="flex items-center gap-3 border-b border-white/[0.08] px-4">
          <Search className="h-4 w-4 text-solar/80" />
          <Command.Input className="cmdk-input" placeholder="Jump to a Short, story, or action..." />
          <kbd className="rounded-md border border-white/[0.1] bg-white/[0.04] px-1.5 py-0.5 font-mono text-[10px] text-white/40">ESC</kbd>
        </div>
        <Command.List className="cmdk-list thin-scrollbar">
          <Command.Empty className="px-4 py-8 text-center text-[12px] text-white/40">No matching Shorts, stories, or commands.</Command.Empty>

          <Command.Group heading="Navigate" className="cmdk-group">
            {TABS.map((t) => (
              <Command.Item key={t.id} className="cmdk-item" onSelect={() => { onNavigate(t.id); onOpenChange(false); }}>
                <t.icon className="h-3.5 w-3.5 text-solar/80" />
                <span>{t.label}</span>
              </Command.Item>
            ))}
          </Command.Group>

          <Command.Group heading="Actions" className="cmdk-group">
            <Command.Item className="cmdk-item" onSelect={() => { onProduce(); onOpenChange(false); }}>
              <Sparkles className="h-3.5 w-3.5 text-solar" />
              <span>Produce Now</span>
            </Command.Item>
            <Command.Item className="cmdk-item" onSelect={() => { onSync(); onOpenChange(false); }}>
              <RefreshCw className="h-3.5 w-3.5 text-kodak" />
              <span>Sync Views</span>
            </Command.Item>
            <Command.Item className="cmdk-item" onSelect={() => { onScout(); onOpenChange(false); }}>
              <Layers3 className="h-3.5 w-3.5 text-teal-300" />
              <span>Run Scout</span>
            </Command.Item>
            <Command.Item className="cmdk-item" onSelect={() => { onToggleAutoPublish(); onOpenChange(false); }}>
              <Zap className="h-3.5 w-3.5 text-amber-300" />
              <span>Toggle Auto-Publish ({snapshot.settings.v2_auto_publish ? "On → Off" : "Off → On"})</span>
            </Command.Item>
            <Command.Item className="cmdk-item" onSelect={() => { onToggleSpider(); onOpenChange(false); }}>
              <Bug className="h-3.5 w-3.5 text-teal-300" />
              <span>Toggle Studio Spider ({spiderEnabled ? "On → Off" : "Off → On"})</span>
            </Command.Item>
          </Command.Group>

          {activeDrafts.length ? (
            <Command.Group heading="Shorts" className="cmdk-group">
              {activeDrafts.map((d) => (
                <Command.Item
                  key={`draft-${d.id}`}
                  value={`short ${d.id} ${d.title} ${d.status}`}
                  className="cmdk-item"
                  onSelect={() => { onFocusDraft(d.id); onOpenChange(false); }}
                >
                  <Film className="h-3.5 w-3.5 text-white/45" />
                  <span className="min-w-0 flex-1 truncate">{truncate(d.title, 56)}</span>
                  <span className="font-mono text-[10px] uppercase text-white/35">#{d.id} · {d.status}</span>
                </Command.Item>
              ))}
            </Command.Group>
          ) : null}

          {queuedIdeas.length ? (
            <Command.Group heading="Stories" className="cmdk-group">
              {queuedIdeas.map((idea) => (
                <Command.Item
                  key={`idea-${idea.id}`}
                  value={`story ${idea.id} ${idea.title}`}
                  className="cmdk-item"
                  onSelect={() => { onFocusStory(idea.id); onOpenChange(false); }}
                >
                  <Layers3 className="h-3.5 w-3.5 text-white/45" />
                  <span className="min-w-0 flex-1 truncate">{truncate(idea.title, 56)}</span>
                  <span className="font-mono text-[10px] text-white/35">#{idea.id}</span>
                </Command.Item>
              ))}
            </Command.Group>
          ) : null}
        </Command.List>
      </Command>
    </Command.Dialog>
  );
}

export function Dashboard({ initial }: { initial: Snapshot }) {
  const [snapshot, setSnapshot] = useState<Snapshot>(initial);
  const [tab, setTab] = useState<Tab>("screening");
  const [busyKeys, setBusyKeys] = useState<Set<string>>(new Set());
  const [toast, setToast] = useState<{ id: number; kind: ToastKind; message: string } | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [lastSyncedAt, setLastSyncedAt] = useState<string | null>(null);
  const [storyMode, setStoryMode] = useState(false);
  const [health, setHealth] = useState<{ stage?: string; busy?: boolean; rssMb?: number | null } | null>(null);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [focusDraftId, setFocusDraftId] = useState<number | null>(null);
  const [featuredDraft, setFeaturedDraft] = useState<Draft | null>(null);
  const [focusStoryId, setFocusStoryId] = useState<number | null>(null);
  const [spiderEnabled, setSpiderEnabled] = useState(true);

  const notify = useCallback((kind: ToastKind, message: string) => {
    setToast({ id: Date.now(), kind, message });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(null), 6000);
    return () => window.clearTimeout(timer);
  }, [toast]);

  useEffect(() => {
    try {
      if (window.localStorage.getItem("klipr:story-mode") === "1") setStoryMode(true);
      const spider = window.localStorage.getItem("klipr_spider_enabled");
      if (spider === "false") setSpiderEnabled(false);
      if (spider === "true") setSpiderEnabled(true);
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const refresh = useCallback(async () => {
    try {
      const data = await apiFetch<Snapshot>("/api/dashboard");
      setSnapshot(data);
      setLastSyncedAt(new Date().toISOString());
      return data;
    } catch (error) {
      notify("error", error instanceof Error ? error.message : "Could not refresh dashboard.");
      return null;
    }
  }, [notify]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    const interval = window.setInterval(() => {
      if (busyKeys.size === 0) void refresh();
    }, 25_000);
    return () => window.clearInterval(interval);
  }, [refresh, busyKeys.size]);

  useEffect(() => {
    const log = snapshot.controllerLogs[0];
    const t = log ? parseLogTelemetry(log) : null;
    setHealth({ stage: t?.stage ?? undefined, busy: false, rssMb: t?.rssMb ?? null });
  }, [snapshot.controllerLogs]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const youtube = params.get("youtube");
    if (!youtube) return;
    const reason = params.get("reason");
    if (youtube === "connected") {
      notify("success", "YouTube connected. Post Now and scheduled uploads are live.");
      setTab("studio");
    } else if (youtube === "denied") {
      notify("error", "Google authorization was cancelled.");
    } else if (youtube === "unconfigured") {
      notify("error", "Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to connect YouTube.");
    } else if (youtube === "error") {
      notify("error", reason || "YouTube connection failed.");
    }
    params.delete("youtube");
    params.delete("reason");
    const query = params.toString();
    window.history.replaceState({}, "", `${window.location.pathname}${query ? `?${query}` : ""}`);
  }, [notify]);

  const ideasById = useMemo(() => {
    const map: Record<number, ViralIdea> = {};
    for (const idea of snapshot.ideas) map[idea.id] = idea;
    return map;
  }, [snapshot.ideas]);

  const withBusy = useCallback(
    async <T,>(key: string, action: () => Promise<T>, success?: string | ((result: T) => string)): Promise<T | null> => {
      setBusyKeys((previous) => new Set(previous).add(key));
      try {
        const result = await action();
        if (success) notify("success", typeof success === "function" ? success(result) : success);
        await refresh();
        return result;
      } catch (error) {
        notify("error", error instanceof Error ? error.message : "Something went wrong.");
        return null;
      } finally {
        setBusyKeys((previous) => {
          const next = new Set(previous);
          next.delete(key);
          return next;
        });
      }
    },
    [notify, refresh],
  );

  const changeV2AutoPublish = useCallback(
    async (value: boolean) => {
      const patch = { v2_auto_publish: value };
      setSnapshot((current) => ({ ...current, settings: { ...current.settings, ...patch } }));
      setBusyKeys((current) => new Set(current).add("settings"));
      try {
        await apiFetch("/api/settings", { method: "PATCH", body: JSON.stringify(patch) });
        notify("success", value ? "Live V2 auto-publish enabled." : "Review mode — V2 auto-publish paused.");
        await refresh();
      } catch (error) {
        setSnapshot((current) => ({ ...current, settings: { ...current.settings, v2_auto_publish: !value } }));
        notify("error", error instanceof Error ? error.message : "Could not update auto-publish.");
      } finally {
        setBusyKeys((current) => { const next = new Set(current); next.delete("settings"); return next; });
      }
    },
    [notify, refresh],
  );

  const saveDraft = useCallback(
    async (id: number, patch: { title?: string; tags?: string[] }) => {
      try {
        await apiFetch(`/api/drafts/${id}`, { method: "PATCH", body: JSON.stringify(patch) });
        await refresh();
      } catch (error) {
        notify("error", error instanceof Error ? error.message : "Could not save draft.");
      }
    },
    [notify, refresh],
  );

  const draftAction = useCallback(
    async (id: number, action: "approve" | "post_now" | "reject" | "restore", options?: { confirmReviewPublish?: boolean }): Promise<void> => {
      const result = await withBusy<DraftActionResponse>(
        `draft-${id}-${action}`,
        () => apiFetch<DraftActionResponse>(`/api/drafts/${id}`, {
          method: "PATCH",
          body: JSON.stringify({ action, ...(options?.confirmReviewPublish ? { confirmReviewPublish: true } : {}) }),
        }),
        (payload) => action === "post_now" && payload.published ? `Published to YouTube — ${payload.published.videoId}` : ACTION_MESSAGES[action],
      );
      if (action === "post_now" && result) setTab("screening");
    },
    [withBusy],
  );

  const addChannel = useCallback(
    async (payload: { channel_id: string; channel_name?: string; niche?: string; avg_views?: number }): Promise<boolean> => {
      setBusyKeys((current) => new Set(current).add("channel-add"));
      try {
        await apiFetch("/api/channels", { method: "POST", body: JSON.stringify(payload) });
        notify("success", "Channel added. The scout will pick it up on the next pass.");
        await refresh();
        return true;
      } catch (error) {
        notify("error", error instanceof Error ? error.message : "Could not add channel.");
        return false;
      } finally {
        setBusyKeys((current) => { const next = new Set(current); next.delete("channel-add"); return next; });
      }
    },
    [notify, refresh],
  );

  const toggleChannel = useCallback(
    async (id: number, active: boolean) => {
      setSnapshot((current) => ({
        ...current,
        channels: current.channels.map((channel) => (channel.id === id ? { ...channel, active } : channel)),
      }));
      await withBusy(`channel-${id}-toggle`, () => apiFetch(`/api/channels/${id}`, { method: "PATCH", body: JSON.stringify({ active }) }), active ? "Channel resumed." : "Channel paused.");
    },
    [withBusy],
  );

  const deleteChannel = useCallback(
    async (id: number) => { await withBusy(`channel-${id}-delete`, () => apiFetch(`/api/channels/${id}`, { method: "DELETE" }), "Channel removed."); },
    [withBusy],
  );

  const generateIdea = useCallback(
    async (id: number, videoMode: VideoMode, voiceover?: File) => {
      await withBusy(`idea-${id}`, async () => {
        if (videoMode === "animated_2d" && voiceover) {
          const form = new FormData();
          form.append("voiceover", voiceover);
          await apiFetch(`/api/ideas/${id}/voiceover`, { method: "POST", body: form });
        }
        return apiFetch(`/api/ideas/${id}`, { method: "PATCH", body: JSON.stringify({ action: "generate", video_mode: videoMode }) });
      }, "V2 cinematic story queued on the render engine.");
    },
    [withBusy],
  );

  const removeIdeaVoiceover = useCallback(
    async (id: number) => { await withBusy(`idea-${id}`, () => apiFetch(`/api/ideas/${id}/voiceover`, { method: "DELETE" }), "Saved voiceover removed."); },
    [withBusy],
  );

  const produceIdea = useCallback(
    async (id: number) => {
      await withBusy<ProduceResponse>(`idea-${id}-produce`, () => apiFetch<ProduceResponse>("/api/produce", { method: "POST", body: JSON.stringify({ idea_id: id }) }), (payload) => payload.status === "accepted" ? `Produce started for idea ${id}.` : `Produce: ${payload.status ?? "queued"}.`);
    },
    [withBusy],
  );

  const requeueIdea = useCallback(
    async (id: number) => { await withBusy(`idea-${id}-requeue`, () => apiFetch(`/api/ideas/${id}`, { method: "PATCH", body: JSON.stringify({ action: "requeue" }) }), `Idea ${id} re-queued.`); },
    [withBusy],
  );

  const skipIdea = useCallback(
    async (id: number) => { await withBusy(`idea-${id}-skip`, () => apiFetch(`/api/ideas/${id}`, { method: "PATCH", body: JSON.stringify({ action: "skip" }) }), `Idea ${id} skipped.`); },
    [withBusy],
  );

  const scoutNow = useCallback(
    async (niche?: string) => {
      const result = await withBusy<ScoutResponse>("scout-now", () => apiFetch<ScoutResponse>("/api/scout", { method: "POST", body: JSON.stringify({ niche: niche ?? null }) }), (payload) => payload.niche ? `Scout running for “${payload.niche}”.` : "Scout running across every niche.");
      if (result?.started) window.setTimeout(() => void refresh(), 20_000);
    },
    [refresh, withBusy],
  );

  const produceNow = useCallback(async () => {
    await withBusy<ProduceResponse>("produce-now", () => apiFetch<ProduceResponse>("/api/produce", { method: "POST", body: "{}" }), (payload) => {
      if (payload.status === "accepted") return "Production started.";
      if (payload.status === "quota_reached") return "Today's production target is complete.";
      if (payload.status === "idle") return "No queued ideas yet. Scout first.";
      if (payload.status === "below_threshold") return `No idea scored high enough yet${payload.idea_id ? ` (idea ${payload.idea_id})` : ""}.`;
      if (payload.status === "busy") return "The engine is already working on a job.";
      if (payload.status === "skipped") return "The engine skipped that idea.";
      return `Produced ${payload.title ?? "a new Short"}${payload.publish?.watch_url ? " and published it" : ""}.`;
    });
  }, [withBusy]);

  const loadStoryPreset = useCallback(async () => {
    setStoryMode(true);
    try { window.localStorage.setItem("klipr:story-mode", "1"); } catch { /* ignore */ }
    notify("success", "Storytelling mode on. Mystery and psychology feeds are loaded for the next scout pass.");
  }, [notify]);

  const toggleSpider = useCallback(() => {
    setSpiderEnabled((prev) => {
      const next = !prev;
      try { window.localStorage.setItem("klipr_spider_enabled", String(next)); } catch { /* ignore */ }
      return next;
    });
  }, []);

  const disconnectYouTube = useCallback(async () => {
    await withBusy("youtube-disconnect", () => apiFetch("/api/settings", { method: "PATCH", body: JSON.stringify({ disconnect_youtube: true }) }), "YouTube disconnected and stored tokens deleted.");
  }, [withBusy]);

  const publishDue = useCallback(async () => {
    const result = await withBusy<PublishResponse>("publish-cycle", () => apiFetch<PublishResponse>("/api/publish", { method: "POST" }), (payload) => {
      if (payload.processed === 0) return "Publish cycle complete — no drafts were due.";
      const failed = payload.results.filter((item) => !item.ok).length;
      return `Published ${payload.posted}/${payload.processed} due draft${payload.processed === 1 ? "" : "s"}${failed ? ` — ${failed} failed` : ""}.`;
    });
    if (result && result.processed > 0) setTab("screening");
  }, [withBusy]);

  const syncViews = useCallback(
    () => void withBusy("metrics-sync", () => apiFetch("/api/metrics/sync", { method: "POST", body: JSON.stringify({ force: true }) }), "Live YouTube stats synced."),
    [withBusy],
  );

  useEffect(() => {
    const timer = window.setInterval(() => { void apiFetch("/api/metrics/sync", { method: "POST", body: "{}" }).catch(() => undefined); }, 15 * 60 * 1000);
    return () => window.clearInterval(timer);
  }, []);

  const posted = useMemo(() => snapshot.drafts.filter((d) => d.status === "posted"), [snapshot.drafts]);
  const totalViews = useMemo(() => posted.reduce((sum, d) => sum + Number(d.views ?? 0), 0), [posted]);
  const inReview = useMemo(() => snapshot.drafts.filter((d) => ["review", "waiting_ok", "approved", "scheduled"].includes(d.status)).length, [snapshot.drafts]);
  const quotaUsed = useMemo(() => {
    const today = istDateKey(snapshot.serverTime);
    return snapshot.drafts.filter((d) => d.status === "posted" && (d.published_at || d.scheduled_for) && istDateKey(d.published_at || d.scheduled_for!) === today).length;
  }, [snapshot.drafts, snapshot.serverTime]);
  const memory = useMemo(() => latestMemory(snapshot.controllerLogs), [snapshot.controllerLogs]);
  const statusStage = health?.stage?.replaceAll("_", " ");
  const statusText = statusStage ? statusStage.charAt(0).toUpperCase() + statusStage.slice(1) : "Ready";

  // Ambient mesh shifts with the active view and featured Short.
  const ambient = useMemo(() => {
    if (tab === "screening") {
      const isPosted = featuredDraft?.status === "posted";
      return isPosted
        ? { a: "rgba(20,184,166,0.14)", b: "rgba(245,158,11,0.11)", c: "rgba(255,90,54,0.08)", focus: "left" as const }
        : { a: "rgba(245,158,11,0.17)", b: "rgba(255,90,54,0.13)", c: "rgba(20,184,166,0.08)", focus: "left" as const };
    }
    if (tab === "storyDeck") return { a: "rgba(245,158,11,0.13)", b: "rgba(20,184,166,0.11)", c: "rgba(255,90,54,0.08)", focus: "center" as const };
    if (tab === "pipeline") return { a: "rgba(255,90,54,0.13)", b: "rgba(20,184,166,0.12)", c: "rgba(245,158,11,0.08)", focus: "right" as const };
    return { a: "rgba(245,158,11,0.12)", b: "rgba(255,90,54,0.11)", c: "rgba(20,184,166,0.1)", focus: "center" as const };
  }, [tab, featuredDraft]);

  const handleFeaturedChange = useCallback((draft: Draft | null) => setFeaturedDraft(draft), []);

  const telemetryById = useMemo(() => Object.fromEntries(
    snapshot.controllerLogs.map((log) => {
      const checks = log.checks as Record<string, unknown>;
      const str = (v: unknown) => (typeof v === "string" || typeof v === "number" ? String(v) : undefined);
      return [log.draft_id ?? -1, {
        writer: str(checks.writer_model) ?? str(checks.writer),
        reviewer: str(checks.reviewer_model) ?? str(checks.reviewer),
        qa: str(log.quality_score),
        reason: log.reason,
      }];
    }).filter(([id]) => id !== -1),
  ), [snapshot.controllerLogs]);

  const syncBusy = busyKeys.has("metrics-sync");
  const produceBusy = busyKeys.has("produce-now") || busyKeys.has("schedule-cycle");
  const setupIssue = !snapshot.configured
    ? snapshot.error ?? "Supabase is not configured. Add your keys to dashboard/.env.local and run supabase/schema.sql."
    : snapshot.error;

  return (
    <div className="relative min-h-screen bg-[#060608] text-white">
      <AmbientCanvas {...ambient} />
      <StudioSpider enabled={spiderEnabled} />

      {/* Floating Glass Command Dock */}
      <header className="sticky top-3 z-50 mx-auto max-w-6xl px-3 sm:px-4">
        <div className="glass-pill flex h-14 items-center justify-between gap-2 rounded-[22px] px-2.5 sm:rounded-full sm:px-3">
          <div className="flex min-w-0 items-center gap-2">
            <button type="button" onClick={() => setTab("screening")} className="flex items-center gap-2" aria-label="klipr home">
              <ApertureMark />
              <span className="hidden text-[15px] font-semibold tracking-tight text-white sm:inline">
                klipr<span className="text-solar">.</span>
              </span>
            </button>
            <button
              type="button"
              onClick={() => setTab("pipeline")}
              title="Jump to Pipeline"
              className="hidden items-center gap-2 rounded-full border border-white/[0.09] bg-white/[0.035] px-2.5 py-1.5 transition hover:bg-white/[0.07] md:inline-flex"
            >
              <span className="h-1.5 w-1.5 rounded-full bg-kodak shadow-[0_0_10px_rgba(20,184,166,0.9)] animate-pulseSoft" />
              <span className="max-w-[120px] truncate font-mono text-[10px] text-white/60">{statusText}</span>
            </button>
          </div>

          <nav className="hidden items-center gap-1 md:flex">
            {TABS.map((t) => {
              const active = tab === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setTab(t.id)}
                  className={cn(
                    "relative rounded-full px-3.5 py-2 text-[12px] font-medium transition-colors",
                    active ? "text-white" : "text-white/45 hover:text-white/80",
                  )}
                >
                  {active ? (
                    <motion.span
                      layoutId="dock-active-pill"
                      transition={{ type: "spring", stiffness: 420, damping: 34 }}
                      className="absolute inset-0 rounded-full border border-solar/25 bg-gradient-to-r from-solar/[0.16] to-coral/[0.1] shadow-[inset_0_1px_0_rgba(255,255,255,0.14),0_0_22px_-10px_rgba(245,158,11,0.7)]"
                    />
                  ) : null}
                  <span className="relative z-10 flex items-center gap-1.5">
                    <t.icon className="h-3.5 w-3.5" />
                    {t.label}
                  </span>
                </button>
              );
            })}
          </nav>

          <div className="flex shrink-0 items-center gap-1.5 sm:gap-2">
            <button
              type="button"
              onClick={() => setPaletteOpen(true)}
              aria-label="Open command palette"
              title="Command palette (⌘K)"
              className="inline-flex h-9 items-center gap-1.5 rounded-full border border-white/[0.09] bg-white/[0.035] px-2.5 text-[11px] text-white/65 transition hover:bg-white/[0.08] hover:text-white"
            >
              <CommandIcon className="h-3.5 w-3.5" />
              <kbd className="hidden font-mono text-[10px] text-white/45 sm:inline">⌘K</kbd>
            </button>

            <div className="group/sync relative">
              <button
                type="button"
                title={lastSyncedAt ? `Last synced ${new Date(lastSyncedAt).toLocaleTimeString()}` : "Sync live stats"}
                onClick={syncViews}
                disabled={syncBusy}
                aria-label="Sync views"
                className="inline-flex h-9 w-9 items-center justify-center rounded-full border border-white/[0.09] bg-white/[0.035] text-white/65 transition hover:bg-white/[0.08] hover:text-white disabled:opacity-50"
              >
                <RefreshCw className={cn("h-3.5 w-3.5", syncBusy && "animate-spin")} />
              </button>
              <span className="pointer-events-none absolute right-0 top-11 z-50 hidden whitespace-nowrap rounded-lg border border-white/[0.1] bg-[#0D0D10]/95 px-2.5 py-1.5 font-mono text-[10px] text-white/70 shadow-lg backdrop-blur-xl group-hover/sync:block">
                {lastSyncedAt ? `Last synced ${new Date(lastSyncedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : "Sync live stats"}
              </span>
            </div>

            <div className="hidden items-center gap-2 rounded-full border border-white/[0.08] bg-white/[0.025] px-2.5 py-1.5 lg:flex">
              <span className="text-[10px] font-medium text-white/55">Auto-Publish</span>
              <Toggle
                checked={snapshot.settings.v2_auto_publish}
                onChange={(v) => void changeV2AutoPublish(v)}
                disabled={busyKeys.has("settings")}
                label="Auto-publish"
              />
            </div>

            <ShimmerButton
              onClick={() => void produceNow()}
              disabled={produceBusy}
              className="h-9 !px-3 sm:!px-4"
              title="Produce a new Short now"
            >
              {produceBusy ? <Activity className="relative z-10 h-3.5 w-3.5 animate-pulse" /> : <Zap className="relative z-10 h-3.5 w-3.5 fill-current" />}
              <span className="relative z-10">Produce</span>
            </ShimmerButton>
          </div>
        </div>

        {/* Mobile tab strip */}
        <nav className="glass-pill mt-2 flex h-10 items-center gap-1 rounded-full p-1 md:hidden">
          {TABS.map((t) => {
            const active = tab === t.id;
            return (
              <button
                key={t.id}
                type="button"
                onClick={() => setTab(t.id)}
                className={cn(
                  "relative flex min-w-0 flex-1 items-center justify-center gap-1 rounded-full px-1 text-[10px] font-medium transition-colors sm:text-[11px]",
                  active ? "text-white" : "text-white/45",
                )}
              >
                {active ? (
                  <motion.span
                    layoutId="dock-active-pill-mobile"
                    transition={{ type: "spring", stiffness: 420, damping: 34 }}
                    className="absolute inset-0 rounded-full border border-solar/25 bg-gradient-to-r from-solar/[0.16] to-coral/[0.1]"
                  />
                ) : null}
                <t.icon className="relative z-10 h-3 w-3 shrink-0" />
                <span className="relative z-10 truncate">{t.label}</span>
              </button>
            );
          })}
        </nav>
      </header>

      {setupIssue ? (
        <div className="relative z-10 mx-auto max-w-6xl px-4 pt-4 sm:px-6">
          <div className="flex items-start gap-3 rounded-2xl border border-amber-300/20 bg-amber-400/[0.06] px-4 py-3 backdrop-blur-xl">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
            <div>
              <p className="text-[12px] font-medium text-amber-100/90">Setup needed</p>
              <p className="mt-1 text-[11px] leading-relaxed text-amber-100/55">{setupIssue}</p>
            </div>
          </div>
        </div>
      ) : null}

      {/* Studio Pulse Strip */}
      <div className="relative z-10 mx-auto max-w-[1500px] px-4 pt-5 sm:px-6">
        <div className="-mx-4 flex items-center gap-2 overflow-x-auto px-4 pb-1 no-scrollbar sm:mx-0 sm:flex-wrap sm:px-0">
          <PulsePill label="Total Views" accent="bg-solar shadow-[0_0_8px_rgba(245,158,11,0.75)]">
            <CountUp value={totalViews} />
          </PulsePill>
          <PulsePill label="Live Shorts" accent="bg-kodak shadow-[0_0_8px_rgba(20,184,166,0.75)]">
            <CountUp value={posted.length} />
          </PulsePill>
          <PulsePill label="In Review" accent="bg-coral shadow-[0_0_8px_rgba(255,90,54,0.75)]">
            <CountUp value={inReview} />
          </PulsePill>
          <div className="glass-pill flex shrink-0 items-center gap-2.5 rounded-full py-1.5 pl-3 pr-4">
            <ProgressRing
              value={quotaUsed}
              max={Math.max(1, snapshot.settings.daily_limit)}
              size={32}
              stroke={3}
              color="#F59E0B"
              label={`${quotaUsed}/${snapshot.settings.daily_limit}`}
            />
            <span className="font-mono text-[9px] uppercase tracking-[0.14em] text-white/45">Daily Quota</span>
          </div>
          <PulsePill label="Peak RAM" accent="bg-teal-300 shadow-[0_0_8px_rgba(94,234,212,0.75)]">
            {memory.rss !== null ? memory.rss.toFixed(0) : "—"} / {memory.child !== null ? memory.child.toFixed(1) : "—"} <span className="text-[10px] font-normal text-white/45">MB</span>
          </PulsePill>
          <div className="ml-auto hidden items-center gap-1.5 font-mono text-[10px] text-white/30 xl:flex">
            <Eye className="h-3 w-3" /> Synced {lastSyncedAt ? new Date(lastSyncedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "just now"}
          </div>
        </div>
      </div>

      <main className="relative z-10 mx-auto max-w-[1500px] px-4 pb-16 pt-6 sm:px-6 sm:pt-8">
        {tab === "screening" ? (
          <DraftsStudio
            drafts={snapshot.drafts}
            ideasById={ideasById}
            busyKeys={busyKeys}
            youtubeConnected={snapshot.settings.youtube_connected}
            nowISO={snapshot.serverTime}
            onSave={saveDraft}
            onAction={draftAction}
            onRefreshViews={syncViews}
            onOpenConnections={() => setTab("studio")}
            telemetryById={telemetryById}
            onFeaturedChange={handleFeaturedChange}
            focusDraftId={focusDraftId}
          />
        ) : null}

        {tab === "storyDeck" ? (
          <ViralRadar
            channels={snapshot.channels}
            ideas={snapshot.ideas}
            busyKeys={busyKeys}
            storyMode={storyMode}
            videoMode={snapshot.settings.video_mode}
            dailyLimit={snapshot.settings.daily_limit}
            quotaUsed={quotaUsed}
            onLoadStoryPreset={loadStoryPreset}
            onAddChannel={addChannel}
            onToggleChannel={toggleChannel}
            onDeleteChannel={deleteChannel}
            onGenerateIdea={generateIdea}
            onRemoveVoiceover={removeIdeaVoiceover}
            onScoutNow={scoutNow}
            onOpenDrafts={() => setTab("screening")}
            onProduceIdea={(id) => produceIdea(id)}
            onRequeueIdea={(id) => requeueIdea(id)}
            onSkipIdea={(id) => skipIdea(id)}
            focusIdeaId={focusStoryId}
          />
        ) : null}

        {tab === "pipeline" ? (
          <BrainController
            brainMemory={snapshot.brainMemory}
            controllerLogs={snapshot.controllerLogs}
            drafts={snapshot.drafts}
            ideas={snapshot.ideas}
          />
        ) : null}

        {tab === "studio" ? (
          <div className="min-w-0 space-y-6">
            <div>
              <p className="font-mono text-[10px] uppercase tracking-[0.24em] text-solar/80">04 · Hardware Deck</p>
              <h1 className="mt-2 text-[28px] font-semibold tracking-tight text-white sm:text-[34px]">
                The <span className="font-serif-edit font-normal italic text-amber-100/90">Studio</span>
              </h1>
            </div>
            <div className="grid items-start gap-5 xl:grid-cols-2">
              <Connections
                settings={snapshot.settings}
                youtubeChannel={snapshot.youtubeChannel}
                infra={snapshot.infra}
                busyKeys={busyKeys}
                statusNote={snapshot.error}
                engineActive={snapshot.configured && snapshot.controllerLogs.length > 0}
                v2PipelineActive={snapshot.drafts.some((d) => Boolean((d.metadata as any)?.qa_score))}
                onDisconnect={disconnectYouTube}
                onPublishDue={publishDue}
              />
              <div className="space-y-5">
                <AutopilotGrid
                  settings={snapshot.settings}
                  drafts={snapshot.drafts}
                  nowISO={snapshot.serverTime}
                  onOpenDrafts={() => setTab("screening")}
                  onToggleAutoPublish={(v) => void changeV2AutoPublish(v)}
                  autoPublishBusy={busyKeys.has("settings")}
                />
                <div className="glass-soft rounded-[20px] px-4 py-3.5">
                  <div className="flex items-center justify-between gap-4">
                    <div className="min-w-0">
                      <p className="text-[12px] font-medium text-white/85">Studio Spider</p>
                      <p className="mt-0.5 text-[10px] text-white/35">Playful mascot roaming the studio. Saved on this device.</p>
                    </div>
                    <Toggle checked={spiderEnabled} onChange={() => toggleSpider()} label="Toggle Studio Spider" />
                  </div>
                </div>
              </div>
            </div>
          </div>
        ) : null}
      </main>

      <div className="pointer-events-none fixed bottom-5 right-5 z-[85] flex flex-col gap-2">
        {toast ? <Toast kind={toast.kind} message={toast.message} onClose={() => setToast(null)} /> : null}
      </div>

      <CommandPalette
        open={paletteOpen}
        onOpenChange={setPaletteOpen}
        snapshot={snapshot}
        onNavigate={setTab}
        onSync={syncViews}
        onProduce={() => void produceNow()}
        onToggleAutoPublish={() => void changeV2AutoPublish(!snapshot.settings.v2_auto_publish)}
        onScout={() => void scoutNow()}
        onFocusDraft={(id) => { setFocusDraftId(id); setTab("screening"); }}
        onFocusStory={(id) => { setFocusStoryId(id); setTab("storyDeck"); }}
        spiderEnabled={spiderEnabled}
        onToggleSpider={toggleSpider}
      />
    </div>
  );
}
