"use client";

import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  Brain,
  CalendarDays,
  Clapperboard,
  PlugZap,
  Radar,
  RefreshCw,
  Rocket,
} from "lucide-react";
import { ControlBar, Logo } from "@/components/control-bar";
import { DraftsStudio } from "@/components/drafts-studio";
import { ViralRadar } from "@/components/viral-radar";
import { AutopilotGrid } from "@/components/autopilot-grid";
import { BrainController } from "@/components/brain-controller";
import { Connections } from "@/components/connections";
import { StudioControlDeck } from "@/components/StudioControlDeck";
import { Toast, type ToastKind } from "@/components/ui";
import { apiFetch } from "@/lib/http";
import { cn } from "@/lib/utils";
import type { Draft, Mode, Snapshot, VideoMode, ViralIdea } from "@/lib/types";

type Tab = "drafts" | "radar" | "brain" | "grid" | "connections";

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

export function Dashboard({ initial }: { initial: Snapshot }) {
  const [snapshot, setSnapshot] = useState<Snapshot>(initial);
  const [tab, setTab] = useState<Tab>("drafts");
  const [busyKeys, setBusyKeys] = useState<Set<string>>(new Set());
  const [toast, setToast] = useState<{ id: number; kind: ToastKind; message: string } | null>(
    null,
  );
  const [refreshing, setRefreshing] = useState(false);
  const [syncNote, setSyncNote] = useState<string | null>(null);
  const [storyMode, setStoryMode] = useState(false);

  const notify = useCallback((kind: ToastKind, message: string) => {
    setToast({ id: Date.now(), kind, message });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(null), 6500);
    return () => window.clearTimeout(timer);
  }, [toast]);

  useEffect(() => {
    try {
      if (window.localStorage.getItem("klipr:story-mode") === "1") setStoryMode(true);
    } catch {
      // localStorage can be unavailable in private mode — story mode still works in-session.
    }
  }, []);

  const refresh = useCallback(async () => {
    try {
      const data = await apiFetch<Snapshot>("/api/dashboard");
      setSnapshot(data);
      return data;
    } catch (error) {
      notify("error", error instanceof Error ? error.message : "Could not refresh dashboard.");
      return null;
    }
  }, [notify]);

  useEffect(() => {
    const interval = window.setInterval(() => {
      if (busyKeys.size === 0) void refresh();
    }, 25_000);
    return () => window.clearInterval(interval);
  }, [refresh, busyKeys.size]);

  // Surface the result of the Google OAuth redirect and clean the URL.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const youtube = params.get("youtube");
    if (!youtube) return;
    const reason = params.get("reason");
    if (youtube === "connected") {
      notify("success", "YouTube connected. Post Now and scheduled uploads are live.");
      setTab("connections");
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
    async <T,>(
      key: string,
      action: () => Promise<T>,
      success?: string | ((result: T) => string),
    ): Promise<T | null> => {
      setBusyKeys((previous) => new Set(previous).add(key));
      try {
        const result = await action();
        if (success) {
          notify("success", typeof success === "function" ? success(result) : success);
        }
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

  const changeSettings = useCallback(
    async (
      patch: Partial<{ mode: Mode; daily_limit: number; video_mode: VideoMode; auto_publish: boolean; v2_auto_publish: boolean }>,
      message: string,
    ) => {
      const previous = snapshot.settings;
      setSnapshot((current) => ({
        ...current,
        settings: { ...current.settings, ...patch },
      }));
      setBusyKeys((current) => new Set(current).add("settings"));
      try {
        await apiFetch("/api/settings", {
          method: "PATCH",
          body: JSON.stringify(patch),
        });
        notify("success", message);
        await refresh();
      } catch (error) {
        setSnapshot((current) => ({ ...current, settings: previous }));
        notify("error", error instanceof Error ? error.message : "Could not update settings.");
      } finally {
        setBusyKeys((current) => {
          const next = new Set(current);
          next.delete("settings");
          return next;
        });
      }
    },
    [notify, refresh, snapshot.settings],
  );

  const saveDraft = useCallback(
    async (id: number, patch: { title?: string; tags?: string[] }) => {
      try {
        await apiFetch(`/api/drafts/${id}`, {
          method: "PATCH",
          body: JSON.stringify(patch),
        });
        await refresh();
      } catch (error) {
        notify("error", error instanceof Error ? error.message : "Could not save draft.");
      }
    },
    [notify, refresh],
  );

  const draftAction = useCallback(
    async (
      id: number,
      action: "approve" | "post_now" | "reject" | "restore",
    ): Promise<void> => {
      const result = await withBusy<DraftActionResponse>(
        `draft-${id}-${action}`,
        () =>
          apiFetch<DraftActionResponse>(`/api/drafts/${id}`, {
            method: "PATCH",
            body: JSON.stringify({ action }),
          }),
        (payload) =>
          action === "post_now" && payload.published
            ? `Published to YouTube · ${payload.published.videoId}`
            : ACTION_MESSAGES[action],
      );
      if (action === "post_now" && result) setTab("drafts");
    },
    [withBusy],
  );

  const addChannel = useCallback(
    async (payload: {
      channel_id: string;
      channel_name?: string;
      niche?: string;
      avg_views?: number;
    }): Promise<boolean> => {
      setBusyKeys((current) => new Set(current).add("channel-add"));
      try {
        await apiFetch("/api/channels", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        notify("success", "Channel added. The scout will pick it up on the next pass.");
        await refresh();
        return true;
      } catch (error) {
        notify("error", error instanceof Error ? error.message : "Could not add channel.");
        return false;
      } finally {
        setBusyKeys((current) => {
          const next = new Set(current);
          next.delete("channel-add");
          return next;
        });
      }
    },
    [notify, refresh],
  );

  const toggleChannel = useCallback(
    async (id: number, active: boolean) => {
      setSnapshot((current) => ({
        ...current,
        channels: current.channels.map((channel) =>
          channel.id === id ? { ...channel, active } : channel,
        ),
      }));
      await withBusy(
        `channel-${id}-toggle`,
        () =>
          apiFetch(`/api/channels/${id}`, {
            method: "PATCH",
            body: JSON.stringify({ active }),
          }),
        active ? "Channel resumed." : "Channel paused.",
      );
    },
    [withBusy],
  );

  const deleteChannel = useCallback(
    async (id: number) => {
      await withBusy(
        `channel-${id}-delete`,
        () => apiFetch(`/api/channels/${id}`, { method: "DELETE" }),
        "Channel removed.",
      );
    },
    [withBusy],
  );

  const generateIdea = useCallback(
    async (id: number, videoMode: VideoMode, voiceover?: File) => {
      const animated = videoMode === "animated_2d";
      await withBusy(
        `idea-${id}`,
        async () => {
          // Upload the optional custom katha voiceover first. It is stored on
          // the idea and the Python worker renders against it automatically.
          if (animated && voiceover) {
            const form = new FormData();
            form.append("voiceover", voiceover);
            await apiFetch(`/api/ideas/${id}/voiceover`, { method: "POST", body: form });
          }
          return apiFetch(`/api/ideas/${id}`, {
            method: "PATCH",
            body: JSON.stringify({ action: "generate", video_mode: videoMode }),
          });
        },
        animated
          ? "Cartoon Katha queued. The Python worker will animate it on its next cycle."
          : videoMode === "motion_graphics"
            ? "Motion graphics explainer queued. The Python worker will render it on its next cycle."
            : "Reel queued. The Python worker will render it on its next cycle.",
      );
    },
    [withBusy],
  );

  const removeIdeaVoiceover = useCallback(
    async (id: number) => {
      await withBusy(
        `idea-${id}`,
        () => apiFetch(`/api/ideas/${id}/voiceover`, { method: "DELETE" }),
        "Saved voiceover removed.",
      );
    },
    [withBusy],
  );

  const scoutNow = useCallback(
    async (niche?: string) => {
      const result = await withBusy<ScoutResponse>(
        "scout-now",
        () =>
          apiFetch<ScoutResponse>("/api/scout", {
            method: "POST",
            body: JSON.stringify({ niche: niche ?? null }),
          }),
        (payload) =>
          payload.niche
            ? `Spider running for “${payload.niche}”. Fresh outliers land in the radar shortly.`
            : "Spider running across every niche. Fresh outliers land in the radar shortly.",
      );
      if (result?.started) {
        window.setTimeout(() => void refresh(), 20_000);
      }
    },
    [refresh, withBusy],
  );

  const produceNow = useCallback(async () => {
    await withBusy<ProduceResponse>(
      "produce-now",
      () => apiFetch<ProduceResponse>("/api/produce", { method: "POST", body: "{}" }),
      (payload) => {
        if (payload.status === "accepted") return "Production started. Follow the live pipeline above.";
        if (payload.status === "quota_reached") return "Today's production target is complete.";
        if (payload.status === "idle") return "No queued ideas yet. Scout first.";
        if (payload.status === "below_threshold") {
          return `No idea scored high enough yet${payload.idea_id ? ` (idea ${payload.idea_id})` : ""}.`;
        }
        if (payload.status === "busy") return "The engine is already working on a job.";
        if (payload.status === "skipped") return "The engine skipped that idea.";
        return `Produced ${payload.title ?? "a new Short"}${payload.publish?.watch_url ? " and published it" : ""}.`;
      },
    );
  }, [withBusy]);

  const loadStoryPreset = useCallback(async () => {    setStoryMode(true);
    try {
      window.localStorage.setItem("klipr:story-mode", "1");
    } catch {
      // Persisting is best-effort; the studio still switches mode for this session.
    }
    notify(
      "success",
      "Storytelling mode on. Mystery, true-story and psychology feeds are loaded for the next scout pass.",
    );
  }, [notify]);

  const disconnectYouTube = useCallback(async () => {
    await withBusy(
      "youtube-disconnect",
      () =>
        apiFetch("/api/settings", {
          method: "PATCH",
          body: JSON.stringify({ disconnect_youtube: true }),
        }),
      "YouTube disconnected and stored tokens deleted.",
    );
  }, [withBusy]);

  const publishDue = useCallback(async () => {
    const result = await withBusy<PublishResponse>(
      "publish-cycle",
      () => apiFetch<PublishResponse>("/api/publish", { method: "POST" }),
      (payload) => {
        if (payload.processed === 0) return "Publish cycle complete — no drafts were due.";
        const failed = payload.results.filter((item) => !item.ok).length;
        return `Published ${payload.posted}/${payload.processed} due draft${
          payload.processed === 1 ? "" : "s"
        }${failed ? ` · ${failed} failed` : ""}.`;
      },
    );
    if (result && result.processed > 0) setTab("drafts");
  }, [withBusy]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      void apiFetch("/api/metrics/sync", { method: "POST", body: "{}" }).catch(() => undefined);
    }, 15 * 60 * 1000);
    return () => window.clearInterval(timer);
  }, []);

  const manualRefresh = useCallback(async () => {
    setRefreshing(true);
    setSyncNote(null);
    const data = await refresh();
    setRefreshing(false);
    setSyncNote(data ? `Synced ${new Date().toLocaleTimeString()}` : "Sync failed");
    window.setTimeout(() => setSyncNote(null), 3500);
  }, [refresh]);

  const waitingCount = snapshot.drafts.filter((draft) => draft.status === "waiting_ok").length;
  const radarCount = snapshot.ideas.filter(
    (idea) => idea.status === "queued" || idea.status === "processing",
  ).length;
  const scheduledCount = snapshot.drafts.filter(
    (draft) => draft.status === "scheduled" || draft.status === "approved",
  ).length;
  const blockedCount = snapshot.controllerLogs.filter((log) => !log.passed).length;

  const tabs: Array<{
    id: Tab;
    label: string;
    shortLabel: string;
    icon: ReactNode;
    count?: number;
    dot?: boolean;
  }> = [
    {
      id: "drafts",
      label: "Drafts & Studio",
      shortLabel: "Studio",
      icon: <Clapperboard className="h-3.5 w-3.5" />,
      count: waitingCount || undefined,
    },
    {
      id: "radar",
      label: "Live Viral Radar",
      shortLabel: "Radar",
      icon: <Radar className="h-3.5 w-3.5" />,
      count: radarCount || undefined,
    },
    {
      id: "brain",
      label: "Brain & Controller",
      shortLabel: "Brain",
      icon: <Brain className="h-3.5 w-3.5" />,
      count: blockedCount || undefined,
    },
    {
      id: "grid",
      label: "Weekly Autopilot",
      shortLabel: "Week",
      icon: <CalendarDays className="h-3.5 w-3.5" />,
      count: scheduledCount || undefined,
    },
    {
      id: "connections",
      label: "Connections",
      shortLabel: "Links",
      icon: <PlugZap className="h-3.5 w-3.5" />,
      dot: snapshot.settings.youtube_connected,
    },
  ];

  const setupIssue = !snapshot.configured
    ? snapshot.error ??
      "Supabase is not configured. Add your keys to dashboard/.env.local and run supabase/schema.sql."
    : snapshot.error;

  return (
    <div className="min-h-screen">
      <ControlBar
        settings={snapshot.settings}
        channels={snapshot.channels}
        busy={busyKeys.has("settings")}
        onModeChange={(mode) =>
          void changeSettings(
            { mode },
            mode === "autopilot"
              ? "Autopilot on. New drafts will schedule themselves."
              : "Ask-First on. Every draft waits for your approval.",
          )
        }
        onDailyLimitChange={(limit) =>
          void changeSettings({ daily_limit: limit }, `Daily limit set to ${limit} video${limit === 1 ? "" : "s"}.`)
        }
        onVideoModeChange={(videoMode) =>
          void changeSettings(
            { video_mode: videoMode },
            videoMode === "animated_2d"
              ? "Studio format: Cartoon Katha. New ideas will render as AI storybook katha stories."
              : videoMode === "motion_graphics"
                ? "Studio format: Motion Graphics. New ideas will render as animated card explainers."
                : "Studio format: Dark Cinematic. New ideas will render with scene plates and Ken Burns motion.",
          )
        }
      />

      <StudioControlDeck snapshot={snapshot} busy={busyKeys.has("produce-now") || busyKeys.has("autopilot-cycle")}
        settingsBusy={busyKeys.has("settings")} onProduce={() => void produceNow()}
        onCycle={() => void withBusy("autopilot-cycle", () => apiFetch("/api/autopilot", { method: "POST" }), "Autopilot cycle started. Follow the live pipeline.")}
        onAutoPublish={value => void changeSettings({ v2_auto_publish: value }, value ? "Live V2 auto-publish enabled." : "Review mode — V2 auto-publish paused.")}
        onSyncViews={() => void withBusy("metrics-sync", () => apiFetch("/api/metrics/sync", { method: "POST", body: "{}" }), "Live YouTube stats synced.")} />

      {setupIssue ? (
        <div className="mx-auto max-w-[1500px] px-4 pt-5 sm:px-6">
          <div className="flex flex-col gap-3 rounded-2xl border border-amber-300/20 bg-amber-300/[0.045] px-4 py-3.5 sm:flex-row sm:items-start">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
            <div className="flex-1">
              <p className="text-xs font-semibold text-amber-100/90">Finish connecting Klipr</p>
              <p className="mt-1 text-[11px] leading-relaxed text-amber-100/45">{setupIssue}</p>
              <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[10px] text-amber-100/35">
                <span>1 · Run supabase/schema.sql or migration_v2.sql</span>
                <span>2 · Fill dashboard/.env.local</span>
                <span>3 · Start engine/worker.py</span>
              </div>
            </div>
          </div>
        </div>
      ) : null}

      <div className="mx-auto max-w-[1500px] px-4 sm:px-6">
        <nav className="flex items-center gap-1 overflow-x-auto border-b border-white/[0.06] no-scrollbar">
          {tabs.map((item) => {
            const active = tab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setTab(item.id)}
                className={cn(
                  "group relative flex shrink-0 items-center gap-2 whitespace-nowrap px-3 py-3.5 text-[12px] font-semibold transition",
                  active ? "text-white" : "text-white/35 hover:text-white/65",
                )}
              >
                <span className={cn("transition", active ? "text-acid" : "text-white/25")}>
                  {item.icon}
                </span>
                <span className="hidden sm:inline">{item.label}</span>
                <span className="sm:hidden">{item.shortLabel}</span>
                {item.count ? (
                  <span
                    className={cn(
                      "rounded-full px-1.5 py-0.5 text-[9px] font-bold",
                      active ? "bg-acid/15 text-acid" : "bg-white/[0.05] text-white/30",
                    )}
                  >
                    {item.count}
                  </span>
                ) : null}
                {item.dot ? (
                  <span
                    className={cn(
                      "h-1.5 w-1.5 rounded-full",
                      snapshot.settings.youtube_connected
                        ? "bg-emerald-300 shadow-[0_0_8px_rgba(110,231,183,0.7)]"
                        : "bg-white/20",
                    )}
                  />
                ) : null}
                {active ? (
                  <span className="absolute inset-x-2 -bottom-px h-px bg-gradient-to-r from-transparent via-acid to-transparent" />
                ) : null}
              </button>
            );
          })}

          <div className="ml-auto hidden shrink-0 items-center gap-2 py-2 sm:flex">
            {syncNote ? (
              <span className="text-[9px] text-white/25">{syncNote}</span>
            ) : null}
            <button
              type="button"
              onClick={() => void produceNow()}
              disabled={busyKeys.has("produce-now")}
              className="flex items-center gap-1.5 rounded-lg border border-acid/20 bg-acid/[0.06] px-2.5 py-1.5 text-[10px] font-medium text-acid transition hover:bg-acid/[0.12] disabled:opacity-50"
              title="Produce the top queued idea on the remote engine"
            >
              <Rocket className={cn("h-3 w-3", busyKeys.has("produce-now") && "animate-spin")} />
              Produce Now
            </button>
            <button
              type="button"
              onClick={() => void manualRefresh()}
              className="flex items-center gap-1.5 rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-1.5 text-[10px] font-medium text-white/35 transition hover:bg-white/[0.05] hover:text-white/70"
            >
              <RefreshCw className={cn("h-3 w-3", refreshing && "animate-spin")} />
              Sync
            </button>
          </div>
        </nav>
      </div>

      <main className="mx-auto max-w-[1500px] px-4 py-7 sm:px-6">
        {tab === "drafts" ? (
          <DraftsStudio
            drafts={snapshot.drafts}
            ideasById={ideasById}
            busyKeys={busyKeys}
            youtubeConnected={snapshot.settings.youtube_connected}
            nowISO={snapshot.serverTime}
            onSave={saveDraft}
            onAction={draftAction}
            onOpenConnections={() => setTab("connections")}
          />
        ) : null}

        {tab === "radar" ? (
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
            onOpenDrafts={() => setTab("drafts")}
          />
        ) : null}

        {tab === "brain" ? (
          <BrainController
            brainMemory={snapshot.brainMemory}
            controllerLogs={snapshot.controllerLogs}
            drafts={snapshot.drafts}
            ideas={snapshot.ideas}
          />
        ) : null}

        {tab === "grid" ? (
          <AutopilotGrid
            settings={snapshot.settings}
            drafts={snapshot.drafts}
            nowISO={snapshot.serverTime}
            onOpenDrafts={() => setTab("drafts")}
          />
        ) : null}

        {tab === "connections" ? (
          <Connections
            settings={snapshot.settings}
            youtubeChannel={snapshot.youtubeChannel}
            infra={snapshot.infra}
            busyKeys={busyKeys}
            statusNote={snapshot.error}
            onDisconnect={disconnectYouTube}
            onPublishDue={publishDue}
          />
        ) : null}
      </main>

      <footer className="mx-auto flex max-w-[1500px] flex-col gap-3 border-t border-white/[0.05] px-4 py-6 text-[10px] text-white/20 sm:flex-row sm:items-center sm:justify-between sm:px-6">
        <div className="flex items-center gap-3">
          <Logo />
          <span className="hidden h-4 w-px bg-white/[0.07] sm:block" />
          <span className="hidden sm:block">Autonomous Shorts Studio</span>
        </div>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <span>Next.js · Supabase · FFmpeg</span>
          <span className="hidden text-white/10 sm:inline">·</span>
          <span className="font-mono text-white/30">cinematic_story_v2 · 720p · 24fps</span>
          <span className="text-acid/30">$0 / month</span>
        </div>
      </footer>

      <div className="pointer-events-none fixed bottom-5 right-5 z-50 flex flex-col gap-2">
        {toast ? (
          <Toast
            kind={toast.kind}
            message={toast.message}
            onClose={() => setToast(null)}
          />
        ) : null}
      </div>
    </div>
  );
}
