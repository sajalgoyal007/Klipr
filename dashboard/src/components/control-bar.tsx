"use client";

import { useEffect, useState } from "react";
import { Activity, Play, RefreshCw, Rocket, Youtube } from "lucide-react";
import { cn } from "@/lib/utils";
import type { PublicSettings } from "@/lib/types";

interface TopBarProps {
  settings: PublicSettings;
  busy?: boolean;
  produceBusy?: boolean;
  syncBusy?: boolean;
  lastSyncedAt?: string | null;
  latestRssLabel?: string | null;
  onProduce: () => void;
  onSyncViews: () => void;
}

interface Heartbeat {
  running?: boolean;
  busy?: boolean;
  stage?: string;
  job?: { stage?: string };
}

export function Logo() {
  return (
    <div className="flex items-center gap-2.5">
      <div className="relative grid h-9 w-9 place-items-center overflow-hidden rounded-xl bg-acid shadow-glow">
        <Play className="h-3.5 w-3.5 translate-x-[1px] fill-[#07080a] text-[#07080a]" />
        <span className="absolute right-1.5 top-1.5 h-1 w-1 rounded-full bg-[#07080a]/70" />
      </div>
      <div className="leading-none">
        <div className="text-[19px] font-extrabold tracking-[-0.055em] text-white">
          klipr<span className="text-acid">.</span>
        </div>
        <div className="mt-1 hidden text-[8px] font-semibold uppercase tracking-[0.24em] text-white/25 sm:block">
          Shorts Studio
        </div>
      </div>
    </div>
  );
}

export function ControlBar({
  settings,
  busy,
  produceBusy,
  syncBusy,
  lastSyncedAt,
  latestRssLabel,
  onProduce,
  onSyncViews,
}: TopBarProps) {
  const [health, setHealth] = useState<Heartbeat | null>(null);

  useEffect(() => {
    let disposed = false;
    const controller = new AbortController();
    async function poll() {
      try {
        const res = await fetch("https://klipr-engine.onrender.com/health", {
          cache: "no-store",
          signal: controller.signal,
        });
        if (!res.ok) throw new Error("health failed");
        const data = (await res.json()) as Heartbeat;
        if (!disposed) setHealth(data);
      } catch {
        if (!disposed) setHealth({ running: false });
      }
    }
    void poll();
    const timer = window.setInterval(() => void poll(), 15000);
    return () => {
      disposed = true;
      controller.abort();
      window.clearInterval(timer);
    };
  }, []);

  const stage = String(health?.job?.stage ?? health?.stage ?? (health?.busy ? "busy" : "idle"))
    .replaceAll("_", " ");
  const heartbeatOk = health?.running !== false;
  const heartbeatText = health === null ? "Connecting engine" : !heartbeatOk ? "Engine offline" : stage === "idle" ? "Idle · Ready" : stage;
  const syncLabel = lastSyncedAt
    ? `Last synced ${new Date(lastSyncedAt).toLocaleTimeString()}`
    : "Not synced yet";

  return (
    <header className="studio-header sticky top-0 z-40 border-b border-white/[0.06] bg-[#090B10]/82 backdrop-blur-xl">
      <div className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-acid/40 to-transparent" />
      <div className="mx-auto flex max-w-[1500px] flex-wrap items-center gap-3 px-4 py-3 sm:px-6">
        <div className="flex items-center gap-3">
          <Logo />
          <span className="hidden h-7 w-px bg-white/[0.08] md:block" />
        </div>

        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <span
            className={cn(
              "inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-[11px] font-semibold",
              heartbeatOk
                ? "border-emerald-300/18 bg-emerald-400/[0.06] text-emerald-200"
                : "border-amber-300/20 bg-amber-300/[0.06] text-amber-200",
            )}
            title={latestRssLabel ?? heartbeatText}
          >
            <span className={cn("h-1.5 w-1.5 rounded-full", heartbeatOk ? "animate-pulseSoft bg-emerald-300" : "bg-amber-300")} />
            <Activity className="h-3 w-3 opacity-80" />
            <span className="truncate max-w-[220px]">{heartbeatText}</span>
            {latestRssLabel ? <span className="text-white/35">· {latestRssLabel}</span> : null}
          </span>

          <span
            className={cn(
              "inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-[11px] font-semibold",
              settings.youtube_connected
                ? "border-sky-300/18 bg-sky-400/[0.06] text-sky-100"
                : "border-white/[0.08] bg-white/[0.03] text-white/40",
            )}
          >
            <Youtube className={cn("h-3.5 w-3.5", settings.youtube_connected ? "text-red-400" : "text-white/30")} />
            {settings.youtube_connected ? "YouTube OAuth connected" : "YouTube not connected"}
          </span>
        </div>

        <div className="ml-auto flex items-center gap-2">
          <button
            type="button"
            onClick={onSyncViews}
            disabled={busy || syncBusy}
            className="inline-flex items-center gap-2 rounded-xl border border-white/[0.08] bg-white/[0.03] px-3 py-2 text-[11px] font-semibold text-white/65 transition hover:bg-white/[0.06] hover:text-white disabled:opacity-50"
            title={syncLabel}
          >
            <RefreshCw className={cn("h-3.5 w-3.5", syncBusy && "animate-spin")} />
            <span className="hidden sm:inline">Sync Views</span>
            <span className="hidden lg:inline text-white/30">· {syncLabel}</span>
          </button>

          <button
            type="button"
            onClick={onProduce}
            disabled={busy || produceBusy || health?.busy}
            className="inline-flex items-center gap-2 rounded-xl border border-acid/25 bg-acid px-3.5 py-2 text-[11px] font-bold text-[#070a03] shadow-[0_8px_24px_-10px_rgba(200,255,63,0.7)] transition hover:brightness-105 disabled:opacity-50"
          >
            <Rocket className={cn("h-3.5 w-3.5", produceBusy && "animate-spin")} />
            Produce Now
          </button>
        </div>
      </div>
    </header>
  );
}
