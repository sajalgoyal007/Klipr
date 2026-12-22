"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { motion } from "framer-motion";
import {
  Activity,
  AlertTriangle,
  ArrowUpRight,
  Clapperboard,
  Clock3,
  ListChecks,
  Radar,
  RefreshCw,
  Settings2,
} from "lucide-react";
import { DraftsStudio } from "@/components/drafts-studio";
import { ViralRadar } from "@/components/viral-radar";
import { BrainController } from "@/components/brain-controller";
import { AutopilotGrid } from "@/components/autopilot-grid";
import { Connections } from "@/components/connections";
import { Toast, Toggle, type ToastKind } from "@/components/ui";
import { apiFetch } from "@/lib/http";
import { cn } from "@/lib/utils";
import type { Draft, Snapshot, VideoMode, ViralIdea } from "@/lib/types";

type Tab = "library" | "queue" | "logs" | "settings";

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

function useCountUp(value: number, duration = 700) {
  const [display, setDisplay] = useState(0);
  const fromRef = useRef(0);
  useEffect(() => {
    const start = performance.now();
    const from = fromRef.current;
    const delta = value - from;
    if (delta === 0) return;
    let raf = 0;
    const tick = (now: number) => {
      const t = Math.min(1, (now - start) / duration);
      const eased = 1 - Math.pow(1 - t, 3);
      const next = Math.round(from + delta * eased);
      setDisplay(next);
      if (t < 1) raf = requestAnimationFrame(tick);
      else fromRef.current = value;
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [value, duration]);
  return display;
}

function MetricPill({ label, value }: { label: string; value: number | string }) {
  const numeric = typeof value === "number";
  const animated = useCountUp(numeric ? value : 0);
  return (
    <div className="flex items-baseline gap-2 px-3 py-2">
      <span className="text-[18px] font-semibold tracking-tight text-white tabular-nums">
        {numeric ? animated.toLocaleString("en-US") : value}
      </span>
      <span className="text-[11px] text-white/40">{label}</span>
    </div>
  );
}

export function Dashboard({ initial }: { initial: Snapshot }) {
  const [snapshot, setSnapshot] = useState<Snapshot>(initial);
  const [tab, setTab] = useState<Tab>("library");
  const [busyKeys, setBusyKeys] = useState<Set<string>>(new Set());
  const [toast, setToast] = useState<{ id: number; kind: ToastKind; message: string } | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [lastSyncedAt, setLastSyncedAt] = useState<string | null>(null);
  const [storyMode, setStoryMode] = useState(false);
  const [health, setHealth] = useState<{ stage?: string; busy?: boolean; rssMb?: number | null } | null>(null);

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
    } catch {
      // ignore
    }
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

  // Derive status dot and VmRSS from the newest controller checkpoint.
  useEffect(() => {
    const log = snapshot.controllerLogs[0];
    const checks = (log?.checks ?? {}) as Record<string, unknown>;
    const cpList = Array.isArray(checks.v2_rss_checkpoint) ? checks.v2_rss_checkpoint : checks.v2_rss_checkpoint ? [checks.v2_rss_checkpoint] : [];
    const cp = (cpList[cpList.length - 1] ?? {}) as Record<string, unknown>;
    const rss = typeof cp.rss_mb === "number" ? cp.rss_mb : typeof cp.rss === "number" ? cp.rss : typeof checks.rss_mb === "number" ? checks.rss_mb : null;
    const stage = typeof cp.stage === "string" ? cp.stage : undefined;
    setHealth({ stage, busy: false, rssMb: rss });
  }, [snapshot.controllerLogs]);

  // Surface the result of the Google OAuth redirect and clean the URL.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const youtube = params.get("youtube");
    if (!youtube) return;
    const reason = params.get("reason");
    if (youtube === "connected") {
      notify("success", "YouTube connected. Post Now and scheduled uploads are live.");
      setTab("settings");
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
      if (action === "post_now" && result) setTab("library");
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
      const animated = videoMode === "animated_2d";
      await withBusy(`idea-${id}`, async () => {
        if (animated && voiceover) {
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

  const disconnectYouTube = useCallback(async () => {
    await withBusy("youtube-disconnect", () => apiFetch("/api/settings", { method: "PATCH", body: JSON.stringify({ disconnect_youtube: true }) }), "YouTube disconnected and stored tokens deleted.");
  }, [withBusy]);

  const publishDue = useCallback(async () => {
    const result = await withBusy<PublishResponse>("publish-cycle", () => apiFetch<PublishResponse>("/api/publish", { method: "POST" }), (payload) => {
      if (payload.processed === 0) return "Publish cycle complete — no drafts were due.";
      const failed = payload.results.filter((item) => !item.ok).length;
      return `Published ${payload.posted}/${payload.processed} due draft${payload.processed === 1 ? "" : "s"}${failed ? ` — ${failed} failed` : ""}.`;
    });
    if (result && result.processed > 0) setTab("library");
  }, [withBusy]);

  useEffect(() => {
    const timer = window.setInterval(() => { void apiFetch("/api/metrics/sync", { method: "POST", body: "{}" }).catch(() => undefined); }, 15 * 60 * 1000);
    return () => window.clearInterval(timer);
  }, []);

  const posted = useMemo(() => snapshot.drafts.filter((d) => d.status === "posted"), [snapshot.drafts]);
  const totalViews = useMemo(() => posted.reduce((sum, d) => sum + Number(d.views ?? 0), 0), [posted]);
  const inReview = useMemo(() => snapshot.drafts.filter((d) => d.status === "review" || d.status === "waiting_ok" || d.status === "approved" || d.status === "scheduled").length, [snapshot.drafts]);

  const latestRssLabel = (() => {
    const log = snapshot.controllerLogs.find((l) => {
      const c = l.checks as Record<string, unknown> | null;
      return Boolean(c && typeof c === "object" && "v2_rss_checkpoint" in c);
    });
    const cp = (log?.checks as Record<string, any> | undefined)?.v2_rss_checkpoint;
    return typeof cp?.rss_mb === "number" && Number.isFinite(cp.rss_mb) ? `${String(cp.stage ?? "stage").replaceAll("_", " ")} ${cp.rss_mb} MB` : null;
  })();
  const rssMb = health?.rssMb ?? null;
  const statusText = health?.busy ? (health.stage?.replaceAll("_", " ") || "working") : "Ready";
  const statusDot = health?.busy ? "bg-amber-300 shadow-[0_0_0_4px_rgba(252,211,77,0.12)]" : "bg-emerald-400 shadow-[0_0_0_4px_rgba(52,211,153,0.10)]";

  const tabs: Array<{ id: Tab; label: string; shortLabel: string; icon: typeof Clapperboard }> = [
    { id: "library", label: "Library", shortLabel: "Library", icon: Clapperboard },
    { id: "queue", label: "Queue", shortLabel: "Queue", icon: Radar },
    { id: "logs", label: "Logs", shortLabel: "Logs", icon: ListChecks },
    { id: "settings", label: "Settings", shortLabel: "Settings", icon: Settings2 },
  ];

  const setupIssue = !snapshot.configured
    ? snapshot.error ?? "Supabase is not configured. Add your keys to dashboard/.env.local and run supabase/schema.sql."
    : snapshot.error;

  const syncBusy = busyKeys.has("metrics-sync");
  const produceBusy = busyKeys.has("produce-now") || busyKeys.has("schedule-cycle");

  return (
    <div className="min-h-screen bg-[#0A0A0B] text-white">
      {/* Top bar */}
      <header className="sticky top-0 z-50 border-b border-white/[0.07] bg-[#0A0A0B]/90 backdrop-blur-md">
        <div className="mx-auto flex h-14 max-w-[1600px] items-center justify-between gap-3 px-4 sm:px-6">
          <div className="flex min-w-0 items-center gap-3">
            <div className="flex items-center gap-2">
              <span className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-[#FF6B2C] text-[12px] font-bold text-[#0A0A0B]">k</span>
              <span className="hidden text-[15px] font-semibold tracking-tight text-white sm:inline">klipr<span className="text-[#FF6B2C]">.</span></span>
            </div>
            <div className="hidden items-center gap-2 rounded-full border border-white/[0.07] bg-white/[0.02] px-2.5 py-1 lg:flex">
              <span className={cn("h-1.5 w-1.5 rounded-full", statusDot)} />
              <span className="max-w-[140px] truncate text-[11px] text-white/55 capitalize">{statusText}</span>
              {typeof rssMb === "number" ? <span className="text-[11px] text-white/30 tabular-nums">{rssMb.toFixed(0)} MB</span> : null}
            </div>
          </div>

          <nav className="flex min-w-0 flex-1 items-center justify-center gap-1 overflow-x-auto no-scrollbar">
            {tabs.map((t) => {
              const active = tab === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setTab(t.id)}
                  className={cn(
                    "relative shrink-0 rounded-md px-1.5 py-2 text-[12px] font-medium transition-colors sm:px-3 sm:text-[13px]",
                    active ? "text-white" : "text-white/42 hover:text-white/75",
                  )}
                >
                  <span className="relative z-10 flex items-center gap-1.5">
                    <t.icon className="hidden h-3.5 w-3.5 sm:block" />
                    <span className="hidden sm:inline">{t.label}</span>
                    <span className="sm:hidden">{t.shortLabel}</span>
                  </span>
                  {active ? <motion.span layoutId="tab-underline" transition={{ type: "spring", stiffness: 460, damping: 36 }} className="absolute inset-x-2 -bottom-[9px] h-px bg-[#FF6B2C]" /> : null}
                </button>
              );
            })}
          </nav>

          <div className="flex shrink-0 items-center gap-2 sm:gap-3">
            <div className="hidden items-center gap-2 lg:flex">
              <span className="text-[11px] text-white/45">Auto-Publish</span>
              <Toggle
                checked={snapshot.settings.v2_auto_publish}
                onChange={(v) => void changeV2AutoPublish(v)}
                disabled={busyKeys.has("settings")}
                label="Auto-publish"
              />
            </div>
            <button
              type="button"
              title={lastSyncedAt ? `Last synced ${new Date(lastSyncedAt).toLocaleTimeString()}` : "Sync live stats"}
              onClick={() => void withBusy("metrics-sync", () => apiFetch("/api/metrics/sync", { method: "POST", body: JSON.stringify({ force: true }) }), "Live YouTube stats synced.")}
              disabled={syncBusy}
              className="inline-flex h-9 items-center gap-2 rounded-lg border border-white/[0.07] bg-white/[0.02] px-2.5 text-[12px] font-medium text-white/70 transition hover:bg-white/[0.05] hover:text-white disabled:opacity-50 sm:px-3"
            >
              <RefreshCw className={cn("h-3.5 w-3.5", syncBusy && "animate-spin")} />
              <span className="hidden md:inline">Sync</span>
            </button>
            <button
              type="button"
              onClick={() => void produceNow()}
              disabled={produceBusy}
              className="inline-flex h-9 items-center gap-2 rounded-lg bg-[#FF6B2C] px-2.5 text-[12px] font-semibold text-[#0A0A0B] transition hover:bg-[#ff7d47] disabled:opacity-50 sm:px-3.5"
            >
              {produceBusy ? <Activity className="h-3.5 w-3.5 animate-pulse" /> : <ArrowUpRight className="h-3.5 w-3.5" />}
              <span className="hidden sm:inline">Produce Now</span>
            </button>
          </div>
        </div>
      </header>

      {setupIssue ? (
        <div className="mx-auto max-w-[1600px] px-4 pt-4 sm:px-6">
          <div className="flex items-start gap-3 rounded-xl border border-amber-300/15 bg-amber-300/[0.04] px-4 py-3">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
            <div>
              <p className="text-[12px] font-medium text-amber-100/90">Setup needed</p>
              <p className="mt-1 text-[11px] leading-relaxed text-amber-100/50">{setupIssue}</p>
            </div>
          </div>
        </div>
      ) : null}

      <main className="mx-auto max-w-[1600px] px-4 py-6 sm:px-6">
        {tab === "library" ? (
          <div className="space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-4 border-b border-white/[0.07] pb-4">
              <div className="flex flex-wrap items-center divide-x divide-white/[0.07]">
                <MetricPill label="Total Views" value={totalViews} />
                <MetricPill label="Live Shorts" value={posted.length} />
                <MetricPill label="In Review" value={inReview} />
                <div className="flex items-baseline gap-2 px-3 py-2">
                  <span className="text-[18px] font-semibold tracking-tight text-white tabular-nums">{snapshot.settings.v2_auto_publish ? "On" : "Off"}</span>
                  <span className="text-[11px] text-white/40">Auto-Publish</span>
                </div>
                <div className="flex items-baseline gap-2 px-3 py-2">
                  <span className="text-[18px] font-semibold tracking-tight text-white tabular-nums">{snapshot.settings.daily_limit}/day</span>
                  <span className="text-[11px] text-white/40">Daily Quota</span>
                </div>
              </div>
              <div className="flex items-center gap-2 text-[11px] text-white/35">
                <Clock3 className="h-3.5 w-3.5" />
                <span>Synced {lastSyncedAt ? new Date(lastSyncedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "just now"}</span>
                {latestRssLabel ? <span className="hidden text-white/20 sm:inline">· {latestRssLabel}</span> : null}
              </div>
            </div>

            <DraftsStudio
              drafts={snapshot.drafts}
              ideasById={ideasById}
              busyKeys={busyKeys}
              youtubeConnected={snapshot.settings.youtube_connected}
              nowISO={snapshot.serverTime}
              onSave={saveDraft}
              onAction={draftAction}
              onRefreshViews={() => void withBusy("metrics-sync", () => apiFetch("/api/metrics/sync", { method: "POST", body: JSON.stringify({ force: true }) }), "Live YouTube stats refreshed.")}
              onOpenConnections={() => setTab("settings")}
              telemetryById={Object.fromEntries(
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
              )}
            />
          </div>
        ) : null}

        {tab === "queue" ? (
          <ViralRadar
            channels={snapshot.channels}
            ideas={snapshot.ideas}
            busyKeys={busyKeys}
            storyMode={storyMode}
            videoMode={snapshot.settings.video_mode}
            onLoadStoryPreset={loadStoryPreset}
            onAddChannel={addChannel}
            onToggleChannel={toggleChannel}
            onDeleteChannel={deleteChannel}
            onGenerateIdea={generateIdea}
            onRemoveVoiceover={removeIdeaVoiceover}
            onScoutNow={scoutNow}
            onOpenDrafts={() => setTab("library")}
            onProduceIdea={(id) => produceIdea(id)}
            onRequeueIdea={(id) => requeueIdea(id)}
            onSkipIdea={(id) => skipIdea(id)}
          />
        ) : null}

        {tab === "logs" ? (
          <BrainController
            brainMemory={snapshot.brainMemory}
            controllerLogs={snapshot.controllerLogs}
            drafts={snapshot.drafts}
            ideas={snapshot.ideas}
          />
        ) : null}

        {tab === "settings" ? (
          <div className="space-y-6">
            <div>
              <h1 className="text-[22px] font-semibold tracking-tight text-white">Settings</h1>
              <p className="mt-1 text-[13px] text-white/42">Connections, autopilot, and publishing controls.</p>
            </div>
            <div className="grid gap-5 xl:grid-cols-2">
              <div className="min-w-0">
                <Connections
                  settings={snapshot.settings}
                  youtubeChannel={snapshot.youtubeChannel}
                  infra={snapshot.infra}
                  busyKeys={busyKeys}
                  statusNote={snapshot.error}
                  onDisconnect={disconnectYouTube}
                  onPublishDue={publishDue}
                />
              </div>
              <div className="min-w-0 space-y-5">
                <div className="overflow-hidden rounded-2xl border border-white/[0.07] bg-[#111114] p-5">
                  <div className="flex flex-wrap items-start justify-between gap-4">
                    <div>
                      <p className="text-[14px] font-semibold text-white">Autopilot &amp; Cron</p>
                      <p className="mt-1 text-[12px] leading-relaxed text-white/42">Control live publishing and external keep-awake / cron triggers.</p>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="text-[11px] text-white/45">Auto-Publish</span>
                      <Toggle checked={snapshot.settings.v2_auto_publish} onChange={(v) => void changeV2AutoPublish(v)} disabled={busyKeys.has("settings")} label="Auto-publish" />
                    </div>
                  </div>
                  <div className="mt-4 grid grid-cols-2 gap-3">
                    <div className="rounded-xl border border-white/[0.07] bg-white/[0.02] p-3">
                      <p className="text-[11px] text-white/40">Daily quota</p>
                      <p className="mt-1 text-[18px] font-semibold tabular-nums text-white">{snapshot.settings.daily_limit}<span className="ml-1 text-[12px] font-normal text-white/35">/ day</span></p>
                    </div>
                    <div className="rounded-xl border border-white/[0.07] bg-white/[0.02] p-3">
                      <p className="text-[11px] text-white/40">Mode</p>
                      <p className="mt-1 text-[18px] font-semibold text-white">{snapshot.settings.v2_auto_publish ? "Live" : "Review"}</p>
                    </div>
                  </div>
                  <div className="mt-4 rounded-xl border border-white/[0.07] bg-black/20 p-4">
                    <p className="text-[11px] font-medium text-white/55">External cron / keep-awake</p>
                    <div className="mt-3 space-y-2 text-[12px]">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="rounded-md bg-white/[0.06] px-1.5 py-0.5 font-mono text-[10px] text-white/70">GET</span>
                        <code className="font-mono text-[11px] text-white/65">https://klipr-engine.onrender.com/health</code>
                        <span className="text-white/30">every ≤ 14 min (public)</span>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="rounded-md bg-[#FF6B2C]/15 px-1.5 py-0.5 font-mono text-[10px] text-[#FF8A5A]">POST</span>
                        <code className="font-mono text-[11px] text-white/65">https://klipr-engine.onrender.com/autopilot</code>
                      </div>
                      <p className="text-[11px] leading-relaxed text-white/35">Body: <code className="font-mono text-white/55">{"{}"}</code> · <code className="font-mono text-white/55">Content-Type: application/json</code>. Send <code className="font-mono text-white/55">Authorization: Bearer &lt;secret&gt;</code> only if an autopilot/API secret is configured in env.</p>
                    </div>
                  </div>
                </div>
                <AutopilotGrid settings={snapshot.settings} drafts={snapshot.drafts} nowISO={snapshot.serverTime} onOpenDrafts={() => setTab("library")} />
              </div>
            </div>
          </div>
        ) : null}
      </main>

      <div className="pointer-events-none fixed bottom-5 right-5 z-50 flex flex-col gap-2">
        {toast ? <Toast kind={toast.kind} message={toast.message} onClose={() => setToast(null)} /> : null}
      </div>
    </div>
  );
}
