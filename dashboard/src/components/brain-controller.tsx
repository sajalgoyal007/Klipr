"use client";

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Clock3, Filter, X } from "lucide-react";
import { EmptyState } from "@/components/ui";
import { cn, timeAgo, truncate } from "@/lib/utils";
import type { BrainMemory, ControllerLog, Draft, ViralIdea } from "@/lib/types";

interface BrainControllerProps {
  brainMemory: BrainMemory[];
  controllerLogs: ControllerLog[];
  drafts: Draft[];
  ideas: ViralIdea[];
}

type LogFilter = "all" | "rss" | "errors";

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : value && typeof value === "object" ? [value] : [];
}

function num(value: unknown): number | null {
  const n = typeof value === "number" ? value : typeof value === "string" ? Number(value) : NaN;
  return Number.isFinite(n) ? n : null;
}

function rssCheckpoints(value: unknown): Record<string, unknown>[] {
  return asArray(value).map(asRecord).filter((r) => Object.keys(r).length > 0);
}

function latestRss(logs: ControllerLog[]): { latest: number | null; childPeak: number | null; lastRun: string | null } {
  let latest: number | null = null;
  let childPeak: number | null = null;
  let lastRun: string | null = null;
  for (const log of logs) {
    if (!lastRun) lastRun = log.created_at;
    const checks = asRecord(log.checks);
    for (const cp of rssCheckpoints(checks.v2_rss_checkpoint)) {
      const rss = num(cp.rss_mb ?? cp.rss ?? cp.memory_mb);
      const peak = num(cp.child_peak_rss_mb ?? cp.peak_rss_mb ?? cp.child_rss_mb);
      const at = typeof cp.at === "string" ? cp.at : log.created_at;
      if (rss !== null && latest === null) latest = rss;
      if (peak !== null && (childPeak === null || peak > childPeak)) childPeak = peak;
      if (!lastRun && at) lastRun = at;
    }
    const topRss = num(checks.rss_mb);
    const topPeak = num(checks.child_peak_rss_mb);
    if (topRss !== null && latest === null) latest = topRss;
    if (topPeak !== null && (childPeak === null || topPeak > childPeak)) childPeak = topPeak;
  }
  return { latest, childPeak, lastRun };
}

function Stat({ label, value, tone = "text-white" }: { label: string; value: string; tone?: string }) {
  return (
    <div className="rounded-xl border border-white/[0.07] bg-white/[0.02] px-4 py-3">
      <p className="text-[11px] text-white/40">{label}</p>
      <p className={cn("mt-1 text-[20px] font-semibold tracking-tight tabular-nums", tone)}>{value}</p>
    </div>
  );
}

function RulesDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-[70]">
      <button aria-label="Close" className="absolute inset-0 bg-black/55 backdrop-blur-[2px]" onClick={onClose} />
      <aside className="absolute inset-y-0 right-0 flex w-full max-w-[620px] flex-col border-l border-white/[0.07] bg-[#0A0A0B] shadow-2xl">
        <div className="flex items-center justify-between gap-4 border-b border-white/[0.07] px-5 py-4">
          <div>
            <p className="text-[11px] font-medium uppercase tracking-[0.14em] text-white/35">V2 rules</p>
            <h2 className="mt-1 text-[15px] font-semibold text-white">Publishing & QA rules</h2>
          </div>
          <button onClick={onClose} className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-white/[0.07] bg-white/[0.03] text-white/60 hover:text-white"><X className="h-4 w-4" /></button>
        </div>
        <div className="flex-1 overflow-y-auto px-5 py-5 text-[13px] leading-7 text-white/68">
          <ul className="space-y-3">
            <li><span className="font-medium text-white/88">V2 auto-publish gate:</span> A V2 draft is published automatically only when <code className="font-mono text-[11px] text-white/75">v2_auto_publish=true</code> and it passes hard QA, dedup, and duration verification.</li>
            <li><span className="font-medium text-white/88">Review-only fallback:</span> If auto-publish is off, or any gate fails, the draft stays in review with an explicit reason.</li>
            <li><span className="font-medium text-white/88">Manual override:</span> Manual <code className="font-mono text-[11px] text-white/75">Post Now</code> for a review-only draft requires explicit confirmation and sends <code className="font-mono text-[11px] text-white/75">confirmReviewPublish: true</code>.</li>
            <li><span className="font-medium text-white/88">Evidence gate:</span> Curated/story-bank facts must pass evidence checks; missing/weak evidence blocks production.</li>
            <li><span className="font-medium text-white/88">Dedup:</span> Posted-topic fingerprints block duplicate/near-duplicate publishes.</li>
            <li><span className="font-medium text-white/88">Health:</span> <code className="font-mono text-[11px] text-white/75">GET /health</code> is public; autopilot may require Bearer auth only when configured in env.</li>
          </ul>
        </div>
      </aside>
    </div>
  );
}

export function BrainController({ controllerLogs }: BrainControllerProps) {
  const [filter, setFilter] = useState<LogFilter>("all");
  const [visibleCount, setVisibleCount] = useState(15);
  const [rulesOpen, setRulesOpen] = useState(false);

  const { latest, childPeak, lastRun } = useMemo(() => latestRss(controllerLogs), [controllerLogs]);
  const reviewBlockCount = useMemo(() => controllerLogs.filter((l) => !l.passed).length, [controllerLogs]);

  const filtered = useMemo(() => {
    return controllerLogs.filter((log) => {
      const checks = asRecord(log.checks);
      const hasRss = rssCheckpoints(checks.v2_rss_checkpoint).length > 0 || num(checks.rss_mb) !== null || num(checks.child_peak_rss_mb) !== null;
      if (filter === "rss") return hasRss;
      if (filter === "errors") return !log.passed;
      return true;
    });
  }, [controllerLogs, filter]);

  const visible = filtered.slice(0, visibleCount);

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-[22px] font-semibold tracking-tight text-white">Logs</h1>
          <p className="mt-1 text-[13px] text-white/42">Runtime health, QA outcomes, and V2 checkpoints.</p>
        </div>
        <button type="button" onClick={() => setRulesOpen(true)} className="inline-flex h-9 items-center gap-2 self-start rounded-lg border border-white/[0.07] bg-white/[0.03] px-3 text-[12px] font-medium text-white/80 hover:bg-white/[0.06]">
          View V2 Rules
        </button>
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Latest VmRSS MB" value={latest !== null ? `${latest.toFixed(0)} MB` : "—"} />
        <Stat label="Child Peak MB" value={childPeak !== null ? `${childPeak.toFixed(0)} MB` : "—"} />
        <Stat label="Last Run" value={lastRun ? timeAgo(lastRun) : "—"} />
        <Stat label="Review/Block Count" value={String(reviewBlockCount)} tone={reviewBlockCount > 0 ? "text-amber-200" : "text-white"} />
      </div>

      <div className="flex items-center gap-2">
        <span className="inline-flex items-center gap-2 text-[11px] text-white/35 mr-1"><Filter className="h-3.5 w-3.5" /> Filter</span>
        {([
          ["all", "All"],
          ["rss", "RSS Only"],
          ["errors", "Errors"],
        ] as const).map(([id, label]) => (
          <button
            key={id}
            type="button"
            onClick={() => { setFilter(id); setVisibleCount(15); }}
            className={cn("rounded-md px-3 py-1.5 text-[12px] font-medium transition", filter === id ? "bg-white/[0.08] text-white" : "text-white/42 hover:text-white/72")}
          >
            {label}
          </button>
        ))}
        <span className="ml-auto text-[11px] text-white/30 tabular-nums">{filtered.length} entries</span>
      </div>

      <div className="overflow-hidden rounded-2xl border border-white/[0.07] bg-[#111114]">
        {visible.length === 0 ? (
          <div className="p-8">
            <EmptyState icon={<Clock3 className="h-6 w-6" />} title="No log entries" description="Controller and RSS checkpoints will appear here after runs." />
          </div>
        ) : (
          <div className="divide-y divide-white/[0.05]">
            {visible.map((log) => {
              const checks = asRecord(log.checks);
              const checkpoints = rssCheckpoints(checks.v2_rss_checkpoint);
              const lastCp = checkpoints[checkpoints.length - 1];
              const rss = lastCp ? num(lastCp.rss_mb ?? lastCp.rss ?? lastCp.memory_mb) : num(checks.rss_mb);
              const stage = lastCp && typeof lastCp.stage === "string" ? lastCp.stage : (typeof checks.stage === "string" ? checks.stage : null);
              return (
                <div key={log.id} className="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-start sm:justify-between">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      {log.passed ? <CheckCircle2 className="h-4 w-4 text-emerald-300/80" /> : <AlertTriangle className="h-4 w-4 text-amber-300/80" />}
                      <span className={cn("text-[12px] font-medium", log.passed ? "text-white/80" : "text-amber-100/85")}>
                        {log.passed ? "Passed" : "Blocked / review"}
                      </span>
                      <span className="text-[11px] text-white/30 tabular-nums">QA {Number(log.quality_score ?? 0).toFixed(0)}</span>
                      {log.draft_id ? <span className="text-[11px] text-white/25">draft #{log.draft_id}</span> : null}
                      {stage ? <span className="rounded-md border border-white/[0.07] bg-white/[0.03] px-1.5 py-0.5 text-[10px] text-white/45">{stage.replaceAll("_", " ")}</span> : null}
                      {rss !== null ? <span className="rounded-md border border-white/[0.07] bg-white/[0.03] px-1.5 py-0.5 text-[10px] text-white/45 tabular-nums">RSS {rss.toFixed(0)} MB</span> : null}
                    </div>
                    <p className="mt-1 text-[12px] leading-relaxed text-white/45">{log.reason ? truncate(log.reason, 180) : "No reason recorded."}</p>
                  </div>
                  <div className="shrink-0 text-[11px] text-white/30 tabular-nums sm:pt-0.5">{timeAgo(log.created_at)}</div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {filtered.length > visibleCount ? (
        <div className="flex justify-center">
          <button type="button" onClick={() => setVisibleCount((c) => c + 15)} className="inline-flex h-9 items-center rounded-lg border border-white/[0.07] bg-white/[0.02] px-4 text-[12px] font-medium text-white/70 hover:bg-white/[0.05]">Load more</button>
        </div>
      ) : null}

      <RulesDrawer open={rulesOpen} onClose={() => setRulesOpen(false)} />
    </div>
  );
}
