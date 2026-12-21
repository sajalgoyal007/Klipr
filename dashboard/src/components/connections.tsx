"use client";

import { useEffect, useState } from "react";
import {
  ArrowUpRight,
  Check,
  CheckCircle2,
  Clock3,
  CloudUpload,
  Copy,
  Gauge,
  KeyRound,
  Link2,
  Loader2,
  LockKeyhole,
  PlugZap,
  RefreshCw,
  Rocket,
  Server,
  ShieldCheck,
  Sparkles,
  Unplug,
  Video,
  Youtube,
  Zap,
} from "lucide-react";
import { Button, PageHeading } from "@/components/ui";
import { cn } from "@/lib/utils";
import type {
  InfraStatus,
  PublicSettings,
  YouTubeChannelInfo,
} from "@/lib/types";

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
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      setCopied(false);
    }
  }

  return (
    <div>
      <span className="label mb-1.5 block">{label}</span>
      <div className="flex items-stretch gap-2">
        <code className="min-w-0 flex-1 overflow-x-auto whitespace-nowrap rounded-lg border border-white/[0.07] bg-black/35 px-3 py-2 font-mono text-[10px] leading-relaxed text-white/50">
          {value || "…"}
        </code>
        <button
          type="button"
          onClick={() => void copy()}
          aria-label={`Copy ${label}`}
          className="grid w-9 shrink-0 place-items-center rounded-lg border border-white/[0.07] bg-white/[0.03] text-white/35 transition hover:bg-white/[0.07] hover:text-white"
        >
          {copied ? <Check className="h-3.5 w-3.5 text-acid" /> : <Copy className="h-3.5 w-3.5" />}
        </button>
      </div>
    </div>
  );
}

function ReadinessRow({
  label,
  hint,
  ok,
  optional,
}: {
  label: string;
  hint: string;
  ok: boolean;
  optional?: boolean;
}) {
  return (
    <div className="flex items-center gap-3 px-4 py-3">
      <span
        className={cn(
          "grid h-6 w-6 shrink-0 place-items-center rounded-md border",
          ok
            ? "border-emerald-300/20 bg-emerald-400/[0.07] text-emerald-300"
            : "border-white/[0.06] bg-white/[0.02] text-white/20",
        )}
      >
        {ok ? <CheckCircle2 className="h-3 w-3" /> : <span className="h-1 w-1 rounded-full bg-white/25" />}
      </span>
      <div className="min-w-0 flex-1">
        <p className="text-[11px] font-medium text-white/70">{label}</p>
        <p className="truncate text-[9px] text-white/25">{hint}</p>
      </div>
      <span
        className={cn(
          "rounded-full border px-2 py-0.5 text-[8px] font-bold uppercase tracking-wider",
          ok
            ? "border-emerald-300/15 bg-emerald-400/[0.06] text-emerald-300/80"
            : "border-white/[0.06] bg-white/[0.02] text-white/25",
        )}
      >
        {ok ? "Ready" : optional ? "Optional" : "Off"}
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
  onDisconnect,
  onPublishDue,
}: ConnectionsProps) {
  const [origin, setOrigin] = useState(process.env.NEXT_PUBLIC_APP_URL ?? "");
  const [disconnecting, setDisconnecting] = useState(false);

  useEffect(() => {
    if (!origin) setOrigin(window.location.origin);
  }, [origin]);

  const callbackUrl = `${origin || "http://localhost:3000"}/api/auth/youtube/callback`;
  const cronUrl = `${origin || "http://localhost:3000"}/api/cron/publish`;
  const publishBusy = busyKeys.has("publish-cycle");
  const connected = settings.youtube_connected;

  return (
    <div className="animate-rise">
      <PageHeading
        eyebrow="Connections"
        title={
          <>
            Plug in your <span className="text-acid">channel.</span>
          </>
        }
        description="Link YouTube whenever you are ready. Klipr stores OAuth tokens server-side, refreshes them automatically, and uploads through the official Data API."
        actions={
          <span
            className={cn(
              "flex items-center gap-2 rounded-full border px-3 py-2 text-[10px] font-semibold",
              connected
                ? "border-emerald-300/20 bg-emerald-400/[0.06] text-emerald-300"
                : "border-white/[0.07] bg-white/[0.02] text-white/35",
            )}
          >
            <span
              className={cn(
                "h-1.5 w-1.5 rounded-full",
                connected ? "bg-emerald-300" : "bg-white/25",
              )}
            />
            {connected ? "YouTube connected" : "YouTube not connected"}
          </span>
        }
      />

      {statusNote ? (
        <div className="mb-5 rounded-xl border border-white/[0.07] bg-white/[0.025] px-4 py-3 text-[11px] text-white/50">
          {statusNote}
        </div>
      ) : null}

      <div className="grid gap-6 xl:grid-cols-[1.25fr_0.85fr]">
        <div className="space-y-6">
          <section className="panel overflow-hidden">
            <div className="flex items-center gap-3 border-b border-white/[0.06] px-5 py-4">
              <div className="grid h-10 w-10 place-items-center rounded-xl border border-red-400/15 bg-red-500/[0.08] text-red-400">
                <Youtube className="h-5 w-5" />
              </div>
              <div className="flex-1">
                <h2 className="text-sm font-semibold text-white/85">YouTube Channel</h2>
                <p className="mt-0.5 text-[10px] text-white/30">
                  OAuth 2.0 · youtube.upload + youtube.readonly
                </p>
              </div>
              {connected ? (
                <span className="chip border-emerald-300/20 bg-emerald-400/[0.06] text-emerald-300">
                  <ShieldCheck className="h-3 w-3" />
                  Linked
                </span>
              ) : null}
            </div>

            <div className="p-5">
              {connected ? (
                <div className="space-y-5">
                  <div className="flex items-center gap-4 rounded-xl border border-white/[0.06] bg-white/[0.02] p-4">
                    {youtubeChannel?.thumbnail ? (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img
                        src={youtubeChannel.thumbnail}
                        alt=""
                        className="h-12 w-12 rounded-full border border-white/10 object-cover"
                      />
                    ) : (
                      <div className="grid h-12 w-12 place-items-center rounded-full border border-white/10 bg-black/30 text-white/30">
                        <Youtube className="h-5 w-5" />
                      </div>
                    )}
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-semibold text-white/85">
                        {youtubeChannel?.title || "Connected YouTube channel"}
                      </p>
                      <p className="mt-1 flex flex-wrap items-center gap-2 text-[10px] text-white/30">
                        <span className="flex items-center gap-1 text-emerald-300/70">
                          <CheckCircle2 className="h-2.5 w-2.5" />
                          Upload ready
                        </span>
                        {youtubeChannel?.channel_id ? (
                          <span className="font-mono">
                            {youtubeChannel.channel_id.slice(0, 14)}…
                          </span>
                        ) : null}
                      </p>
                    </div>
                    <a
                      href="/api/auth/youtube"
                      className="btn-ghost shrink-0 text-[10px]"
                    >
                      <RefreshCw className="h-3 w-3" />
                      Reconnect
                    </a>
                  </div>

                  <div className="grid gap-2 text-[10px] text-white/35 sm:grid-cols-2">
                    <span className="flex items-center gap-1.5">
                      <Check className="h-3 w-3 text-emerald-300/70" />
                      Tokens encrypted at rest by Supabase
                    </span>
                    <span className="flex items-center gap-1.5">
                      <Check className="h-3 w-3 text-emerald-300/70" />
                      Access tokens refresh automatically
                    </span>
                    <span className="flex items-center gap-1.5">
                      <Check className="h-3 w-3 text-emerald-300/70" />
                      Service-role key never reaches the browser
                    </span>
                    <span className="flex items-center gap-1.5">
                      <Check className="h-3 w-3 text-emerald-300/70" />
                      Vertical uploads auto-detected as Shorts
                    </span>
                  </div>

                  <div className="flex items-center justify-between gap-3 border-t border-white/[0.06] pt-4">
                    <p className="text-[10px] text-white/25">
                      Revoke Klipr&apos;s access and clear stored tokens.
                    </p>
                    <Button
                      variant="danger"
                      loading={disconnecting}
                      onClick={() => {
                        if (!window.confirm("Disconnect the YouTube channel and delete stored tokens?")) {
                          return;
                        }
                        setDisconnecting(true);
                        void onDisconnect().finally(() => setDisconnecting(false));
                      }}
                    >
                      <Unplug className="h-3.5 w-3.5" />
                      Disconnect
                    </Button>
                  </div>
                </div>
              ) : (
                <div className="space-y-5">
                  <div className="flex items-start gap-4 rounded-xl border border-white/[0.06] bg-white/[0.02] p-4">
                    <div className="grid h-11 w-11 shrink-0 place-items-center rounded-full border border-white/[0.07] bg-black/25 text-white/20">
                      <PlugZap className="h-5 w-5" />
                    </div>
                    <div>
                      <p className="text-xs font-semibold text-white/75">No channel linked</p>
                      <p className="mt-1 text-[11px] leading-relaxed text-white/35">
                        Connect now or later. Drafts keep rendering and scheduling in the
                        meantime — nothing is uploaded until you approve it.
                      </p>
                    </div>
                  </div>

                  {!infra.googleOAuth ? (
                    <div className="rounded-xl border border-amber-300/15 bg-amber-300/[0.04] p-3.5">
                      <p className="flex items-center gap-2 text-[11px] font-semibold text-amber-200/90">
                        <KeyRound className="h-3.5 w-3.5" />
                        Google OAuth credentials are missing
                      </p>
                      <p className="mt-1.5 text-[10px] leading-relaxed text-amber-100/40">
                        Add <span className="font-mono">GOOGLE_CLIENT_ID</span> and{" "}
                        <span className="font-mono">GOOGLE_CLIENT_SECRET</span> to{" "}
                        <span className="font-mono">dashboard/.env.local</span>, then restart the
                        server.
                      </p>
                    </div>
                  ) : null}

                  <div className="space-y-2.5">
                    <CopyRow label="Authorized redirect URI" value={callbackUrl} />
                    <p className="text-[10px] leading-relaxed text-white/25">
                      Paste this exact URI into Google Cloud Console → Credentials → OAuth client →
                      Authorized redirect URIs. Enable the YouTube Data API v3 in the same project.
                    </p>
                  </div>

                  <a
                    href="/api/auth/youtube"
                    className={cn(
                      "btn-primary w-full py-3 text-sm",
                      !infra.googleOAuth && "pointer-events-none opacity-40",
                    )}
                  >
                    <Youtube className="h-4 w-4" />
                    Connect YouTube Channel
                    <ArrowUpRight className="h-3.5 w-3.5" />
                  </a>

                  <div className="grid gap-2 text-[10px] text-white/30 sm:grid-cols-2">
                    <span className="flex items-center gap-1.5">
                      <LockKeyhole className="h-3 w-3 text-white/20" />
                      refresh_token stored in settings
                    </span>
                    <span className="flex items-center gap-1.5">
                      <Video className="h-3 w-3 text-white/20" />
                      Shorts uploads up to 3 minutes
                    </span>
                  </div>
                </div>
              )}
            </div>
          </section>

          <section className="panel overflow-hidden">
            <div className="flex items-center gap-3 border-b border-white/[0.06] px-5 py-4">
              <div className="grid h-10 w-10 place-items-center rounded-xl border border-acid/15 bg-acid/[0.06] text-acid">
                <CloudUpload className="h-5 w-5" />
              </div>
              <div className="flex-1">
                <h2 className="text-sm font-semibold text-white/85">Publish Scheduler</h2>
                <p className="mt-0.5 text-[10px] text-white/30">
                  Cron-triggered uploads for due slots
                </p>
              </div>
              <span
                className={cn(
                  "chip",
                  infra.cronSecret
                    ? "border-emerald-300/20 bg-emerald-400/[0.06] text-emerald-300"
                    : "border-amber-300/20 bg-amber-300/[0.07] text-amber-200",
                )}
              >
                <Clock3 className="h-3 w-3" />
                {infra.cronSecret ? "Secret set" : "Open in dev"}
              </span>
            </div>

            <div className="space-y-5 p-5">
              <div className="space-y-2.5">
                <CopyRow label="Cron endpoint" value={cronUrl} />
                <p className="text-[10px] leading-relaxed text-white/25">
                  Call this every 5 minutes. On Vercel, add a cron entry for{" "}
                  <span className="font-mono text-white/40">/api/cron/publish</span>; elsewhere use
                  cron-job.org, GitHub Actions, or systemd timers. Set{" "}
                  <span className="font-mono text-white/40">CRON_SECRET</span> to require{" "}
                  <span className="font-mono text-white/40">Authorization: Bearer …</span>.
                </p>
              </div>

              <div className="grid gap-3 sm:grid-cols-2">
                <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
                  <p className="label mb-1">Daily upload quota</p>
                  <p className="text-lg font-bold text-white/85">~6 / day</p>
                  <p className="mt-0.5 text-[9px] text-white/25">
                    1,600 API units per upload · 10k free
                  </p>
                </div>
                <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
                  <p className="label mb-1">Generation limit</p>
                  <p className="text-lg font-bold text-white/85">{settings.daily_limit} / day</p>
                  <p className="mt-0.5 text-[9px] text-white/25">V2 review mode or live auto-publish</p>
                </div>
              </div>

              <div className="flex flex-col gap-2 border-t border-white/[0.06] pt-4 sm:flex-row sm:items-center sm:justify-between">
                <p className="text-[10px] text-white/25">
                  Posts every scheduled draft whose slot has passed.
                </p>
                <Button
                  variant="primary"
                  loading={publishBusy}
                  onClick={() => void onPublishDue()}
                  className="shrink-0"
                >
                  <Rocket className="h-3.5 w-3.5" />
                  Run publish cycle now
                </Button>
              </div>
            </div>
          </section>
        </div>

        <div className="space-y-6">
          <section className="panel overflow-hidden">
            <div className="border-b border-white/[0.06] px-5 py-4">
              <h2 className="text-sm font-semibold text-white/85">Pipeline readiness</h2>
              <p className="mt-0.5 text-[10px] text-white/30">
                Free services that power each stage
              </p>
            </div>
            <div className="divide-y divide-white/[0.05]">
              <ReadinessRow
                label="Supabase"
                hint="Postgres · Storage · settings"
                ok={infra.supabase}
              />
              <ReadinessRow
                label="Google OAuth"
                hint="Channel linking + token refresh"
                ok={infra.googleOAuth}
              />
              <ReadinessRow
                label="Pexels API"
                hint="Vertical stock b-roll"
                ok={infra.pexels}
                optional
              />
              <ReadinessRow
                label="AI scriptwriter"
                hint="Groq · Gemini · Ollama (OpenAI-compatible)"
                ok={infra.llm}
                optional
              />
              <ReadinessRow
                label="YouTube Data API"
                hint="RSS + view velocity checks"
                ok={infra.youtubeApi}
                optional
              />
              <ReadinessRow
                label="Cron secret"
                hint="Protects /api/cron/publish"
                ok={infra.cronSecret}
                optional
              />
              <ReadinessRow
                label="Dashboard password"
                hint="Optional HTTP Basic auth"
                ok={infra.dashboardAuth}
                optional
              />
            </div>
            <div className="border-t border-white/[0.06] bg-black/15 px-4 py-3">
              <p className="text-[9px] leading-relaxed text-white/20">
                Engine flags mirror <span className="font-mono text-white/35">ENGINE_*</span> values
                in the dashboard env. The Render engine reads its own{" "}
                <span className="font-mono text-white/35">engine/.env</span>.
              </p>
            </div>
          </section>

          <section className="panel overflow-hidden">
            <div className="flex items-center gap-2 border-b border-white/[0.06] px-5 py-4">
              <Sparkles className="h-3.5 w-3.5 text-acid" />
              <h2 className="text-sm font-semibold text-white/85">How Klipr stays $0</h2>
            </div>
            <div className="space-y-3.5 p-5 text-[10px] leading-relaxed text-white/30">
              {[
                {
                  icon: <Server className="h-3.5 w-3.5" />,
                  title: "Supabase free tier",
                  body: "Postgres, auth, and 1 GB of storage — enough for dozens of Shorts.",
                },
                {
                  icon: <Zap className="h-3.5 w-3.5" />,
                  title: "Free AI + stock",
                  body: "Groq / Gemini free tiers or local Ollama; Pexels video API is free.",
                },
                {
                  icon: <Gauge className="h-3.5 w-3.5" />,
                  title: "Free YouTube quota",
                  body: "RSS costs nothing; 10k Data API units cover 5 uploads + scouting daily.",
                },
                {
                  icon: <Link2 className="h-3.5 w-3.5" />,
                  title: "Open-source media",
                  body: "edge-tts, faster-whisper, yt-dlp, and FFmpeg run locally with no keys.",
                },
              ].map((item) => (
                <div key={item.title} className="flex items-start gap-3">
                  <span className="mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded-md border border-white/[0.06] bg-white/[0.02] text-acid/70">
                    {item.icon}
                  </span>
                  <div>
                    <p className="text-[11px] font-semibold text-white/60">{item.title}</p>
                    <p className="mt-0.5">{item.body}</p>
                  </div>
                </div>
              ))}
            </div>
            <div className="border-t border-white/[0.06] bg-black/15 px-4 py-3">
              <p className="flex items-center gap-1.5 text-[9px] text-white/20">
                <Loader2 className="h-2.5 w-2.5" />
                Media is generated locally by the Python engine, not by this server.
              </p>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
