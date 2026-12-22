"use client";

import { useEffect, useMemo, useState } from "react";
import { motion } from "framer-motion";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  AlertTriangle,
  CheckCircle2,
  Clock3,
  FileCode2,
  Filter,
  Radio,
} from "lucide-react";
import { GlassButton, GlassDrawer } from "@/components/cinema";
import { EmptyState } from "@/components/ui";
import { cn, timeAgo, truncate } from "@/lib/utils";
import {
  isTelemetryLog,
  latestMemory,
  parseLogTelemetry,
  pipelineStagesLit,
  telemetrySeries,
} from "@/lib/cinema-data";
import type { BrainMemory, ControllerLog, Draft, ViralIdea } from "@/lib/types";

interface BrainControllerProps {
  brainMemory: BrainMemory[];
  controllerLogs: ControllerLog[];
  drafts: Draft[];
  ideas: ViralIdea[];
}

type LogFilter = "all" | "qa" | "telemetry" | "errors";

const PIPELINE_NODES = [
  { id: "scout", label: "Scout" },
  { id: "fact", label: "Fact Gate" },
  { id: "script", label: "Script" },
  { id: "qa", label: "QA" },
  { id: "tts", label: "TTS" },
  { id: "whisper", label: "Whisper" },
  { id: "flux", label: "6× FLUX" },
  { id: "ffmpeg", label: "FFmpeg" },
  { id: "upload", label: "Upload" },
];

function StatTile({ label, value, tone = "text-white", hint }: { label: string; value: string; tone?: string; hint?: string }) {
  return (
    <div className="glass-soft rounded-[18px] px-4 py-3.5">
      <p className="font-mono text-[9px] uppercase tracking-[0.16em] text-white/38">{label}</p>
      <p className={cn("mt-1.5 text-[22px] font-semibold tracking-tight tabular-nums", tone)}>{value}</p>
      {hint ? <p className="mt-0.5 text-[10px] text-white/30">{hint}</p> : null}
    </div>
  );
}

function AnimatedBeamTrack({ lit }: { lit: Set<string> }) {
  return (
    <div className="glass overflow-hidden rounded-[24px] p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Radio className="h-3.5 w-3.5 text-kodak" />
          <p className="font-mono text-[10px] uppercase tracking-[0.18em] text-white/45">Live render pipeline</p>
        </div>
        <span className="font-mono text-[10px] text-white/30">9 stages · latest run</span>
      </div>

      <div className="mt-5 overflow-x-auto pb-2 thin-scrollbar">
        <div className="relative flex min-w-[860px] items-center justify-between gap-0">
          {/* Glowing connector beams */}
          <div className="pointer-events-none absolute inset-x-6 top-1/2 -translate-y-1/2">
            <div className="flex h-[2px] w-full items-center">
              {Array.from({ length: PIPELINE_NODES.length - 1 }).map((_, i) => {
                const from = PIPELINE_NODES[i];
                const to = PIPELINE_NODES[i + 1];
                const active = lit.has(from.id) && lit.has(to.id);
                return (
                  <div key={i} className="relative h-[2px] flex-1 overflow-visible">
                    <div className={cn("h-full w-full", active ? "bg-gradient-to-r from-kodak/60 via-solar/60 to-coral/60" : "bg-white/10")} />
                    {active ? (
                      <motion.span
                        className="absolute -top-[2px] h-[6px] w-10 rounded-full bg-gradient-to-r from-transparent via-amber-200 to-transparent blur-[1px]"
                        initial={{ left: "-10%" }}
                        animate={{ left: "105%" }}
                        transition={{ duration: 2.4, delay: i * 0.22, repeat: Infinity, ease: "linear" }}
                        style={{ boxShadow: "0 0 12px rgba(245,158,11,0.8)" }}
                      />
                    ) : null}
                  </div>
                );
              })}
            </div>
          </div>

          {PIPELINE_NODES.map((node, index) => {
            const active = lit.has(node.id);
            return (
              <div key={node.id} className="relative z-10 flex w-[92px] shrink-0 flex-col items-center gap-2">
                <div
                  className={cn(
                    "grid h-11 w-11 place-items-center rounded-2xl border text-[11px] font-semibold backdrop-blur-xl transition-all",
                    active
                      ? "border-solar/40 bg-gradient-to-br from-solar/[0.18] to-coral/[0.12] text-amber-100 shadow-[0_0_24px_-6px_rgba(245,158,11,0.65),inset_0_1px_0_rgba(255,255,255,0.16)]"
                      : "border-white/[0.09] bg-white/[0.03] text-white/35",
                  )}
                >
                  {active ? <span className="absolute -right-1 -top-1 h-2 w-2 rounded-full bg-kodak shadow-[0_0_8px_rgba(20,184,166,0.9)]" /> : null}
                  {String(index + 1).padStart(2, "0")}
                </div>
                <span className={cn("text-center text-[10px] font-medium", active ? "text-white/85" : "text-white/35")}>{node.label}</span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

function MemoryChart({ data }: { data: ReturnType<typeof telemetrySeries> }) {
  return (
    <div className="glass rounded-[24px] p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="font-mono text-[10px] uppercase tracking-[0.18em] text-white/45">Memory telemetry</p>
          <p className="mt-1 text-[13px] font-medium text-white/80">VmRSS &amp; child peak across render stages</p>
        </div>
        <div className="flex flex-wrap items-center gap-3 font-mono text-[10px] text-white/50">
          <span className="inline-flex items-center gap-1.5"><span className="h-2 w-2 rounded-full bg-kodak" /> VmRSS</span>
          <span className="inline-flex items-center gap-1.5"><span className="h-2 w-2 rounded-full bg-solar" /> Child Peak</span>
          <span className="inline-flex items-center gap-1.5"><span className="h-0 w-4 border-t border-dashed border-red-400/70" /> 512 MB Ceiling</span>
        </div>
      </div>

      <div className="mt-4 h-[220px] w-full">
        {data.length ? (
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={data} margin={{ top: 8, right: 8, left: -20, bottom: 0 }}>
              <defs>
                <linearGradient id="rssFill" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#14B8A6" stopOpacity={0.3} />
                  <stop offset="100%" stopColor="#14B8A6" stopOpacity={0} />
                </linearGradient>
                <linearGradient id="childFill" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#F59E0B" stopOpacity={0.28} />
                  <stop offset="100%" stopColor="#FF5A36" stopOpacity={0} />
                </linearGradient>
              </defs>
              <CartesianGrid stroke="rgba(255,255,255,0.05)" vertical={false} />
              <XAxis
                dataKey="label"
                stroke="rgba(255,255,255,0.28)"
                tick={{ fill: "rgba(255,255,255,0.4)", fontSize: 9, fontFamily: "var(--font-mono)" }}
                minTickGap={36}
                tickLine={false}
                axisLine={false}
              />
              <YAxis
                stroke="rgba(255,255,255,0.28)"
                tick={{ fill: "rgba(255,255,255,0.4)", fontSize: 9, fontFamily: "var(--font-mono)" }}
                tickLine={false}
                axisLine={false}
                domain={[0, 560]}
              />
              <Tooltip
                cursor={{ stroke: "rgba(245,158,11,0.35)", strokeDasharray: "3 3" }}
                contentStyle={{
                  background: "rgba(10,10,13,0.94)",
                  border: "1px solid rgba(255,255,255,0.12)",
                  borderRadius: 14,
                  fontSize: 11,
                  fontFamily: "var(--font-mono)",
                  color: "#fff",
                }}
                labelStyle={{ color: "rgba(255,255,255,0.6)", marginBottom: 4 }}
              />
              <ReferenceLine y={512} stroke="rgba(248,113,113,0.7)" strokeDasharray="5 5" label={{ value: "512 MB", position: "insideTopRight", fill: "rgba(252,165,165,0.75)", fontSize: 9 }} />
              <Area type="monotone" dataKey="rss" name="VmRSS (MB)" stroke="#14B8A6" strokeWidth={2} fill="url(#rssFill)" isAnimationActive={false} />
              <Area type="monotone" dataKey="child" name="Child Peak (MB)" stroke="#F59E0B" strokeWidth={2} fill="url(#childFill)" isAnimationActive={false} />
            </AreaChart>
          </ResponsiveContainer>
        ) : (
          <div className="grid h-full place-items-center font-mono text-[11px] text-white/30">No telemetry checkpoints yet.</div>
        )}
      </div>
    </div>
  );
}

function RulesDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  return (
    <GlassDrawer open={open} title="Publishing & QA rules" eyebrow="03 · Pipeline · V2" onClose={onClose} wide>
      <ul className="space-y-4 text-[13px] leading-7 text-white/68">
        <li><span className="font-medium text-white/90">V2 auto-publish gate:</span> A V2 draft is published automatically only when <code className="font-mono text-[11px] text-teal-200/85">v2_auto_publish=true</code> and it passes hard QA, dedup, and duration verification.</li>
        <li><span className="font-medium text-white/90">Review-only fallback:</span> If auto-publish is off, or any gate fails, the draft stays in review with an explicit reason.</li>
        <li><span className="font-medium text-white/90">Manual override:</span> Manual <code className="font-mono text-[11px] text-teal-200/85">Post Now</code> for a review-only draft requires explicit confirmation and sends <code className="font-mono text-[11px] text-teal-200/85">confirmReviewPublish: true</code>.</li>
        <li><span className="font-medium text-white/90">Evidence gate:</span> Curated/story-bank facts must pass evidence checks; missing/weak evidence blocks production.</li>
        <li><span className="font-medium text-white/90">Dedup:</span> Posted-topic fingerprints block duplicate/near-duplicate publishes.</li>
        <li><span className="font-medium text-white/90">Memory ceiling:</span> Child peak RSS is observed against the 512 MB render ceiling. <code className="font-mono text-[11px] text-teal-200/85">V2_RSS</code> entries are telemetry, not QA rejections.</li>
        <li><span className="font-medium text-white/90">Health:</span> <code className="font-mono text-[11px] text-teal-200/85">GET /health</code> is public; autopilot may require Bearer auth only when configured in env.</li>
      </ul>
    </GlassDrawer>
  );
}

export function BrainController({ controllerLogs }: BrainControllerProps) {
  const [filter, setFilter] = useState<LogFilter>("all");
  const [visibleCount, setVisibleCount] = useState(15);
  const [rulesOpen, setRulesOpen] = useState(false);

  const { rss, child } = useMemo(() => latestMemory(controllerLogs), [controllerLogs]);
  const realBlockCount = useMemo(
    () => controllerLogs.filter((l) => !isTelemetryLog(l) && !l.passed).length,
    [controllerLogs],
  );
  const series = useMemo(() => telemetrySeries(controllerLogs, 40), [controllerLogs]);
  const lit = useMemo(() => pipelineStagesLit(controllerLogs), [controllerLogs]);
  const lastRun = controllerLogs[0]?.created_at ?? null;

  const filtered = useMemo(() => {
    return controllerLogs.filter((log) => {
      const t = parseLogTelemetry(log);
      if (filter === "telemetry") return t.kind === "telemetry";
      if (filter === "qa") return t.kind === "qa";
      if (filter === "errors") return t.kind === "block";
      return true;
    });
  }, [controllerLogs, filter]);

  const visible = filtered.slice(0, visibleCount);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="font-mono text-[10px] uppercase tracking-[0.24em] text-solar/80">03 · Mission Control</p>
          <h1 className="mt-2 text-[28px] font-semibold tracking-tight text-white sm:text-[34px]">
            Render <span className="font-serif-edit font-normal italic text-amber-100/90">Pipeline</span>
          </h1>
        </div>
        <GlassButton onClick={() => setRulesOpen(true)} className="h-9">
          <FileCode2 className="h-3.5 w-3.5 text-solar" /> View V2 Rules
        </GlassButton>
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatTile label="Latest VmRSS MB" value={rss !== null ? `${rss.toFixed(1)} MB` : "—"} hint="Engine process" />
        <StatTile label="Child Peak MB" value={child !== null ? `${child.toFixed(1)} MB` : "—"} tone="text-teal-200" hint="FFmpeg / render child" />
        <StatTile label="Last Run" value={lastRun ? timeAgo(lastRun) : "—"} hint="Latest checkpoint" />
        <StatTile label="Review / Block Count" value={String(realBlockCount)} tone={realBlockCount > 0 ? "text-amber-200" : "text-kodak"} hint="Real QA rejections only" />
      </div>

      <AnimatedBeamTrack lit={lit} />
      <MemoryChart data={series} />

      <section className="glass overflow-hidden rounded-[24px]">
        <div className="flex flex-wrap items-center gap-2 border-b border-white/[0.08] p-4">
          <span className="mr-1 inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-white/35">
            <Filter className="h-3.5 w-3.5" /> Filter
          </span>
          {([
            ["all", "All"],
            ["qa", "QA Outcomes"],
            ["telemetry", "Telemetry"],
            ["errors", "Errors"],
          ] as const).map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => { setFilter(id); setVisibleCount(15); }}
              className={cn(
                "rounded-full border px-3 py-1.5 text-[11px] font-medium transition",
                filter === id ? "border-white/[0.16] bg-white/[0.09] text-white" : "border-white/[0.07] bg-white/[0.02] text-white/45 hover:text-white/80",
              )}
            >
              {label}
            </button>
          ))}
          <span className="ml-auto font-mono text-[10px] text-white/30 tabular-nums">{filtered.length} entries</span>
        </div>

        {visible.length === 0 ? (
          <div className="p-6">
            <EmptyState icon={<Clock3 className="h-6 w-6" />} title="No log entries" description="Controller and RSS checkpoints appear here after runs." />
          </div>
        ) : (
          <div className="divide-y divide-white/[0.06]">
            {visible.map((log) => {
              const t = parseLogTelemetry(log);
              const isTelemetry = t.kind === "telemetry";
              const isBlock = t.kind === "block";
              return (
                <div key={log.id} className="flex flex-col gap-2 px-4 py-3.5 sm:flex-row sm:items-start sm:justify-between">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      {isTelemetry ? (
                        <span className="inline-flex items-center gap-1.5 rounded-full border border-kodak/25 bg-kodak/[0.09] px-2 py-0.5 text-[10px] font-medium text-teal-200">
                          <span className="h-1.5 w-1.5 rounded-full bg-kodak shadow-[0_0_8px_rgba(20,184,166,0.8)] animate-pulseSoft" />
                          Telemetry
                        </span>
                      ) : isBlock ? (
                        <span className="inline-flex items-center gap-1.5 rounded-full border border-red-300/20 bg-red-400/[0.08] px-2 py-0.5 text-[10px] font-medium text-red-200/90">
                          <AlertTriangle className="h-3 w-3" /> Blocked
                        </span>
                      ) : (
                        <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-300/20 bg-emerald-400/[0.08] px-2 py-0.5 text-[10px] font-medium text-emerald-200/90">
                          <CheckCircle2 className="h-3 w-3" /> QA Outcome
                        </span>
                      )}
                      <span className="font-mono text-[10px] text-white/35 tabular-nums">#{log.id}</span>
                      {log.draft_id ? <span className="font-mono text-[10px] text-white/28">draft #{log.draft_id}</span> : null}
                      {t.stage ? (
                        <span className="rounded-full border border-white/[0.08] bg-white/[0.03] px-2 py-0.5 font-mono text-[10px] text-white/60">
                          {t.stage.replaceAll("_", " ")}
                        </span>
                      ) : null}
                      {t.rssMb !== null ? (
                        <span className="rounded-full border border-kodak/20 bg-kodak/[0.06] px-2 py-0.5 font-mono text-[10px] text-teal-200/85 tabular-nums">
                          VmRSS {t.rssMb.toFixed(1)} MB
                        </span>
                      ) : null}
                      {t.childPeakMb !== null ? (
                        <span className="rounded-full border border-solar/20 bg-solar/[0.07] px-2 py-0.5 font-mono text-[10px] text-amber-200/90 tabular-nums">
                          Child {t.childPeakMb.toFixed(1)} MB
                        </span>
                      ) : null}
                      {!isTelemetry ? (
                        <span className="font-mono text-[10px] text-white/35 tabular-nums">QA {Number(log.quality_score ?? 0)}</span>
                      ) : null}
                    </div>
                    <p className="mt-1.5 text-[12px] leading-relaxed text-white/48">
                      {log.reason ? truncate(log.reason, 220) : "No reason recorded."}
                    </p>
                  </div>
                  <div className="shrink-0 font-mono text-[10px] text-white/30 tabular-nums sm:pt-0.5">{timeAgo(log.created_at)}</div>
                </div>
              );
            })}
          </div>
        )}

        {filtered.length > visibleCount ? (
          <div className="flex justify-center border-t border-white/[0.07] p-4">
            <GlassButton onClick={() => setVisibleCount((c) => c + 15)} className="h-9 px-5">Load more</GlassButton>
          </div>
        ) : null}
      </section>

      <RulesDrawer open={rulesOpen} onClose={() => setRulesOpen(false)} />
    </div>
  );
}
