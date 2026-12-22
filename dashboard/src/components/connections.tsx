"use client";

import { useState } from "react";
import { ArrowUpRight, Check, CheckCircle2, Copy, Link2, PlugZap, RefreshCw, Unplug, Youtube } from "lucide-react";
import { Button } from "@/components/ui";
import { cn } from "@/lib/utils";
import type { InfraStatus, PublicSettings, YouTubeChannelInfo } from "@/lib/types";

interface ConnectionsProps {
  settings: PublicSettings;
  youtubeChannel: YouTubeChannelInfo | null;
  infra: InfraStatus;
  busyKeys: Set<string>;
  statusNote?: string | null;
  onDisconnect: () => Promise<void>;
  onPublishDue: () => Promise<void>;
}

function CopyRow({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    } catch { /* ignore */ }
  }
  return (
    <div>
      <p className="mb-1.5 text-[11px] text-white/45">{label}</p>
      <div className="flex items-stretch gap-2">
        <code className="min-w-0 flex-1 overflow-x-auto whitespace-nowrap rounded-lg border border-white/[0.07] bg-black/20 px-3 py-2 font-mono text-[11px] text-white/55">{value || "—"}</code>
        <button type="button" onClick={() => void copy()} aria-label={`Copy ${label}`} className="grid w-9 shrink-0 place-items-center rounded-lg border border-white/[0.07] bg-white/[0.03] text-white/40 hover:text-white">
          {copied ? <Check className="h-3.5 w-3.5 text-emerald-300" /> : <Copy className="h-3.5 w-3.5" />}
        </button>
      </div>
    </div>
  );
}

function StatusRow({ label, ok, hint }: { label: string; ok: boolean; hint: string }) {
  return (
    <div className="flex items-center justify-between gap-4 py-2.5">
      <div className="min-w-0">
        <p className="text-[12px] text-white/75">{label}</p>
        <p className="mt-0.5 text-[11px] text-white/35">{hint}</p>
      </div>
      <span className={cn("inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10px] font-medium", ok ? "border-emerald-300/15 bg-emerald-400/[0.06] text-emerald-200/85" : "border-white/[0.08] bg-white/[0.03] text-white/35")}>
        <span className={cn("h-1.5 w-1.5 rounded-full", ok ? "bg-emerald-300" : "bg-white/25")} />
        {ok ? "Ready" : "Missing"}
      </span>
    </div>
  );
}

export function Connections({ settings, youtubeChannel, infra, busyKeys, statusNote, onDisconnect, onPublishDue }: ConnectionsProps) {
  const callbackUrl = typeof window !== "undefined" ? `${window.location.origin}/api/auth/youtube/callback` : "/api/auth/youtube/callback";
  const publishBusy = busyKeys.has("publish-cycle");
  const disconnectBusy = busyKeys.has("youtube-disconnect");

  return (
    <div className="overflow-hidden rounded-2xl border border-white/[0.07] bg-[#111114] p-5">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="text-[14px] font-semibold text-white">YouTube connection</p>
          <p className="mt-1 text-[12px] leading-relaxed text-white/42">OAuth for the owner channel used by Post Now and scheduled uploads.</p>
        </div>
        <span className={cn("inline-flex items-center gap-2 rounded-full border px-2.5 py-1 text-[11px] font-medium", settings.youtube_connected ? "border-emerald-300/15 bg-emerald-400/[0.06] text-emerald-200/85" : "border-white/[0.08] bg-white/[0.03] text-white/45")}>
          <span className={cn("h-1.5 w-1.5 rounded-full", settings.youtube_connected ? "bg-emerald-300" : "bg-white/25")} />
          {settings.youtube_connected ? "Connected" : "Not connected"}
        </span>
      </div>

      <div className="mt-5 rounded-xl border border-white/[0.07] bg-white/[0.02] p-4">
        <div className="flex items-start gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-[#FF0000]/12 text-[#FF5A5A]">
            <Youtube className="h-5 w-5" />
          </div>
          <div className="min-w-0 flex-1">
            <p className="text-[13px] font-medium text-white/88">
              {settings.youtube_connected ? (youtubeChannel?.title || "Connected YouTube channel") : "No YouTube channel connected"}
            </p>
            <p className="mt-1 text-[12px] leading-relaxed text-white/42">
              {settings.youtube_connected
                ? "Klipr can publish approved drafts to this channel."
                : "Connect Google/YouTube OAuth to enable publishing. Review drafts can still be generated locally."}
            </p>
            {youtubeChannel?.channel_id ? <p className="mt-2 font-mono text-[10px] text-white/25">{youtubeChannel.channel_id}</p> : null}
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-2">
          <a href="/api/auth/youtube" className="inline-flex h-9 items-center gap-2 rounded-lg bg-[#FF6B2C] px-3.5 text-[12px] font-semibold text-[#0A0A0B] hover:bg-[#ff7d47]">
            <PlugZap className="h-3.5 w-3.5" /> {settings.youtube_connected ? "Reconnect" : "Connect YouTube"}
          </a>
          {settings.youtube_connected ? (
            <button type="button" onClick={() => void onDisconnect()} disabled={disconnectBusy} className="inline-flex h-9 items-center gap-2 rounded-lg border border-white/[0.07] bg-white/[0.02] px-3 text-[12px] font-medium text-white/72 hover:bg-white/[0.05] disabled:opacity-50">
              <Unplug className="h-3.5 w-3.5" /> {disconnectBusy ? "Disconnecting..." : "Disconnect"}
            </button>
          ) : null}
          <button type="button" onClick={() => void onPublishDue()} disabled={publishBusy} className="inline-flex h-9 items-center gap-2 rounded-lg border border-white/[0.07] bg-white/[0.02] px-3 text-[12px] font-medium text-white/72 hover:bg-white/[0.05] disabled:opacity-50">
            <RefreshCw className={cn("h-3.5 w-3.5", publishBusy && "animate-spin")} /> {publishBusy ? "Checking..." : "Run publish cycle"}
          </button>
        </div>
      </div>

      <div className="mt-5">
        <CopyRow label="OAuth callback URL" value={callbackUrl} />
      </div>

      <div className="mt-5 border-t border-white/[0.07] pt-4">
        <p className="text-[11px] font-medium uppercase tracking-[0.12em] text-white/35">Infra status</p>
        <div className="mt-2 divide-y divide-white/[0.05]">
          <StatusRow label="Supabase" ok={infra.supabase} hint="Database and storage" />
          <StatusRow label="Google OAuth" ok={infra.googleOAuth} hint="Client ID / secret configured" />
          <StatusRow label="YouTube API" ok={infra.youtubeApi} hint="Upload and stats access" />
          <StatusRow label="LLM / Pexels" ok={infra.llm || infra.pexels} hint="Generation and visuals" />
        </div>
        {statusNote ? <p className="mt-3 text-[11px] leading-relaxed text-amber-100/55">{statusNote}</p> : null}
      </div>
    </div>
  );
}
