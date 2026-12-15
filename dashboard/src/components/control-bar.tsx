"use client";

import { BarChart3, ChevronDown, Clapperboard, Play, Rocket, ShieldCheck, Sparkles } from "lucide-react";
import { cn } from "@/lib/utils";
import type { Channel, Mode, PublicSettings, VideoMode } from "@/lib/types";

interface ControlBarProps {
  settings: PublicSettings;
  channels: Channel[];
  busy?: boolean;
  onModeChange: (mode: Mode) => void;
  onDailyLimitChange: (limit: number) => void;
  onVideoModeChange: (mode: VideoMode) => void;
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
  channels,
  busy,
  onModeChange,
  onDailyLimitChange,
  onVideoModeChange,
}: ControlBarProps) {
  const activeChannels = channels.filter((channel) => channel.active).length;
  const scoutActive = activeChannels > 0;
  const animated = settings.video_mode === "animated_2d";
  const motion = settings.video_mode === "motion_graphics";

  return (
    <header className="sticky top-0 z-40 border-b border-white/[0.06] bg-[#07080a]/80 backdrop-blur-xl">
      <div className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-acid/40 to-transparent" />
      <div className="mx-auto flex max-w-[1500px] flex-col gap-4 px-4 py-3.5 sm:px-6 lg:flex-row lg:items-center lg:justify-between lg:gap-6">
        <div className="flex items-center justify-between gap-4 lg:justify-start">
          <Logo />
          <div className="hidden h-7 w-px bg-white/[0.08] md:block" />
          <div
            className={cn(
              "flex items-center gap-2 rounded-full border px-3 py-1.5 text-[11px] font-semibold",
              scoutActive
                ? "border-acid/20 bg-acid/[0.06] text-acid"
                : "border-white/[0.08] bg-white/[0.025] text-white/35",
            )}
            title={
              scoutActive
                ? `${activeChannels} channel${activeChannels === 1 ? "" : "s"} monitored via free RSS + YouTube API`
                : "Add a channel in Live Viral Radar to start scouting"
            }
          >
            <span
              className={cn(
                "h-1.5 w-1.5 rounded-full",
                scoutActive ? "animate-pulseSoft bg-acid glow-dot" : "bg-white/25",
              )}
            />
            {scoutActive ? "Scout Active" : "Scout Idle"}
          </div>
          <span className="hidden text-[11px] text-white/25 xl:block">
            Zero-cost autonomous pipeline
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <div
            className={cn(
              "flex items-center rounded-xl border border-white/[0.08] bg-black/30 p-1",
              busy && "opacity-70",
            )}
            role="group"
            aria-label="Publishing mode"
          >
            <button
              type="button"
              disabled={busy}
              onClick={() => onModeChange("ask_first")}
              className={cn(
                "flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[11px] font-semibold transition-all",
                settings.mode === "ask_first"
                  ? "bg-white/[0.09] text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.08)]"
                  : "text-white/35 hover:text-white/70",
              )}
              title="Every draft waits for your approval"
            >
              <ShieldCheck
                className={cn(
                  "h-3.5 w-3.5",
                  settings.mode === "ask_first" ? "text-acid" : "text-white/30",
                )}
              />
              Ask First
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onModeChange("autopilot")}
              className={cn(
                "flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[11px] font-semibold transition-all",
                settings.mode === "autopilot"
                  ? "bg-acid text-[#070a03] shadow-[0_4px_20px_-6px_rgba(200,255,63,0.6)]"
                  : "text-white/35 hover:text-white/70",
              )}
              title="Auto-schedule generated drafts into the next free slot"
            >
              <Rocket className="h-3.5 w-3.5" />
              Autopilot
            </button>
          </div>

          <div
            className={cn(
              "flex items-center rounded-xl border border-white/[0.08] bg-black/30 p-1",
              busy && "opacity-70",
            )}
            role="group"
            aria-label="Studio format"
          >
            <span className="label px-1.5">Studio</span>
            <button
              type="button"
              disabled={busy}
              onClick={() => onVideoModeChange("cinematic")}
              className={cn(
                "flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[11px] font-semibold transition-all",
                !animated && !motion
                  ? "bg-white/[0.09] text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.08)]"
                  : "text-white/35 hover:text-white/70",
              )}
              title="Dark cinematic mystery: AI/stock plates, Ken Burns motion"
            >
              <Clapperboard className={cn("h-3.5 w-3.5", !animated && !motion ? "text-acid" : "text-white/30")} />
              Dark Cinematic
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onVideoModeChange("animated_2d")}
              className={cn(
                "flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[11px] font-semibold transition-all",
                animated
                  ? "bg-acid text-[#070a03] shadow-[0_4px_20px_-6px_rgba(200,255,63,0.6)]"
                  : "text-white/35 hover:text-white/70",
              )}
              title="Cartoon katha: AI storybook plates + illustrated chibi characters, lip-sync + expressions"
            >
              <Sparkles className="h-3.5 w-3.5" />
              Cartoon Katha
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onVideoModeChange("motion_graphics")}
              className={cn(
                "flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[11px] font-semibold transition-all",
                motion
                  ? "bg-acid text-[#070a03] shadow-[0_4px_20px_-6px_rgba(200,255,63,0.6)]"
                  : "text-white/35 hover:text-white/70",
              )}
              title="Motion graphics: stat cards, step workflows, kinetic typography"
            >
              <BarChart3 className="h-3.5 w-3.5" />
              Motion Graphics
            </button>
          </div>

          <div className="flex items-center gap-2.5 rounded-xl border border-white/[0.08] bg-black/30 py-1.5 pl-3 pr-1.5">
            <span className="label whitespace-nowrap">Daily limit</span>
            <div className="relative">
              <select
                value={settings.daily_limit}
                disabled={busy}
                onChange={(event) => onDailyLimitChange(Number(event.target.value))}
                className="h-7 cursor-pointer appearance-none rounded-lg border border-white/[0.07] bg-white/[0.04] pl-2.5 pr-7 text-xs font-bold text-white outline-none transition hover:bg-white/[0.08] focus:border-acid/40"
                aria-label="Daily generation limit"
              >
                {[1, 2, 3, 4, 5].map((value) => (
                  <option key={value} value={value} className="bg-[#0d0f14] text-white">
                    {value} / day
                  </option>
                ))}
              </select>
              <ChevronDown className="pointer-events-none absolute right-2 top-1/2 h-3 w-3 -translate-y-1/2 text-white/35" />
            </div>
          </div>
        </div>
      </div>
    </header>
  );
}
