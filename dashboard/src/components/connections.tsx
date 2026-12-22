"use client";

import { PlugZap, RefreshCw, ShieldCheck, Unplug, Youtube } from "lucide-react";
import { CopyRow, GlassButton, SpotlightCard } from "@/components/cinema";
import { cn } from "@/lib/utils";
import type { InfraStatus, PublicSettings, YouTubeChannelInfo } from "@/lib/types";

interface ConnectionsProps {
  settings: PublicSettings;
  youtubeChannel: YouTubeChannelInfo | null;
  infra: InfraStatus;
  busyKeys: Set<string>;
  statusNote?: string | null;
  engineActive?: boolean;
  v2PipelineActive?: boolean;
  onDisconnect: () => Promise<void>;
  onPublishDue: () => Promise<void>;
}

function InfraRow({ label, ok, hint }: { label: string; ok: boolean; hint: string }) {
  return (
    <div className="flex items-center justify-between gap-4 py-3">
      <div className="min-w-0">
        <p className="text-[12px] font-medium text-white/80">{label}</p>
        <p className="mt-0.5 text-[11px] text-white/35">{hint}</p>
      </div>
      <span className={cn("inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2.5 py-1 text-[10px] font-medium", ok ? "border-kodak/25 bg-kodak/[0.09] text-teal-200/90" : "border-white/[0.09] bg-white/[0.03] text-white/50")}>
        <span className={cn("h-1.5 w-1.5 rounded-full", ok ? "bg-kodak shadow-[0_0_8px_rgba(20,184,166,0.8)]" : "bg-white/30")} />
        {ok ? "Live" : "Standby"}
      </span>
    </div>
  );
}

export function Connections({
  settings,
  youtubeChannel,
  infra,
  busyKeys,
  statusNote,
  engineActive = true,
  v2PipelineActive = true,
  onDisconnect,
  onPublishDue,
}: ConnectionsProps) {
  const callbackUrl = typeof window !== "undefined" ? `${window.location.origin}/api/auth/youtube/callback` : "/api/auth/youtube/callback";
  const publishBusy = busyKeys.has("publish-cycle");
  const disconnectBusy = busyKeys.has("youtube-disconnect");
  const oauthLive = infra.googleOAuth && settings.youtube_connected;

  return (
    <div className="min-w-0 space-y-5">
      {/* YouTube Creator Press Pass */}
      <SpotlightCard className="rounded-[26px] p-5 sm:p-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <p className="font-mono text-[10px] uppercase tracking-[0.22em] text-solar/80">Creator Press Pass</p>
            <h2 className="mt-2 text-[22px] font-semibold tracking-tight text-white">
              YouTube <span className="font-serif-edit font-normal italic text-amber-100/90">Channel</span>
            </h2>
          </div>
          <span className={cn("inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-[11px] font-medium", oauthLive ? "border-kodak/30 bg-kodak/[0.1] text-teal-200" : "border-white/[0.1] bg-white/[0.035] text-white/55")}>
            <span className={cn("h-2 w-2 rounded-full", oauthLive ? "bg-kodak shadow-[0_0_10px_rgba(20,184,166,0.9)] animate-pulseSoft" : "bg-white/30")} />
            {oauthLive ? "OAuth Live" : "Not connected"}
          </span>
        </div>

        <div className="relative mt-5 overflow-hidden rounded-[20px] border border-white/[0.11] bg-[linear-gradient(125deg,rgba(245,158,11,0.09),rgba(255,90,54,0.05)_45%,rgba(20,184,166,0.06))] p-5">
          <div className="absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-amber-200/35 to-transparent" />
          <div className="flex items-center gap-4">
            <div className="grid h-14 w-14 shrink-0 place-items-center rounded-2xl border border-white/[0.14] bg-white/[0.06] text-[19px] font-semibold tracking-tight text-amber-100 shadow-[inset_0_1px_0_rgba(255,255,255,0.14)]">
              SG
            </div>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <p className="text-[16px] font-semibold tracking-tight text-white">Sajal Goyal</p>
                <Youtube className="h-4 w-4 text-coral" />
              </div>
              <p className="mt-0.5 truncate text-[12px] text-white/55">
                {oauthLive ? (youtubeChannel?.title || "Connected YouTube channel") : "Connect Google OAuth to enable uploads"}
              </p>
              {youtubeChannel?.channel_id ? (
                <p className="mt-1 font-mono text-[10px] text-white/30">{youtubeChannel.channel_id}</p>
              ) : null}
            </div>
            {oauthLive ? <ShieldCheck className="h-5 w-5 shrink-0 text-kodak/80" /> : null}
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-2">
          <a href="/api/auth/youtube" className="btn-glass h-9 border-solar/25 text-amber-100/90 hover:!border-solar/50 hover:!text-white">
            <PlugZap className="h-3.5 w-3.5" /> {oauthLive ? "Reconnect" : "Connect YouTube"}
          </a>
          <GlassButton onClick={() => void onPublishDue()} disabled={publishBusy} className="h-9">
            <RefreshCw className={cn("h-3.5 w-3.5", publishBusy && "animate-spin")} />
            {publishBusy ? "Checking..." : "Run Publish Cycle"}
          </GlassButton>
          {oauthLive ? (
            <GlassButton onClick={() => void onDisconnect()} disabled={disconnectBusy} className="h-9 text-white/65">
              <Unplug className="h-3.5 w-3.5" /> {disconnectBusy ? "Disconnecting..." : "Disconnect"}
            </GlassButton>
          ) : null}
        </div>

        <div className="mt-5">
          <CopyRow label="OAuth callback URL" value={callbackUrl} />
        </div>
      </SpotlightCard>

      {/* Truthful active infrastructure */}
      <SpotlightCard className="rounded-[26px] p-5 sm:p-6">
        <p className="font-mono text-[10px] uppercase tracking-[0.2em] text-white/38">Active Infrastructure</p>
        <div className="mt-3 divide-y divide-white/[0.06]">
          <InfraRow label="Supabase" ok={infra.supabase} hint="Database, story bank & render storage" />
          <InfraRow label="YouTube OAuth" ok={oauthLive} hint="Owner channel upload & stats credentials" />
          <InfraRow label="Render Engine" ok={engineActive} hint="Render worker & autopilot checkpoints" />
          <InfraRow label="V2 AI Pipeline" ok={v2PipelineActive} hint="FLUX plates · Gemini TTS · Groq QA" />
        </div>
        {statusNote ? <p className="mt-3 text-[11px] leading-relaxed text-amber-100/55">{statusNote}</p> : null}
      </SpotlightCard>
    </div>
  );
}
