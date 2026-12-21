"use client";

import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  ArrowRight,
  Brain,
  CheckCircle2,
  CircleDot,
  Clock3,
  ListFilter,
  ScanLine,
  ShieldCheck,
  Sparkles,
  TrendingUp,
  XCircle,
  Zap,
} from "lucide-react";
import { EmptyState, PageHeading } from "@/components/ui";
import { cn, formatNumber, timeAgo, truncate } from "@/lib/utils";
import {
  SOURCE_TYPE_LABEL,
  type BrainMemory,
  type ControllerLog,
  type Draft,
  type SourceType,
  type ViralIdea,
} from "@/lib/types";

interface BrainControllerProps {
  brainMemory: BrainMemory[];
  controllerLogs: ControllerLog[];
  drafts: Draft[];
  ideas: ViralIdea[];
}

interface NodePosition {
  x: number;
  y: number;
}

const CHECK_LABELS: Array<[keyof ControllerLog["checks"], string]> = [
  ["audio_ok", "Audio"],
  ["captions_ok", "Captions"],
  ["visuals_ok", "Visuals"],
  ["duration_ok", "Duration"],
  ["size_ok", "File size"],
];

const SOURCE_TONE: Record<SourceType, string> = {
  youtube: "border-red-400/20 bg-red-500/[0.08] text-red-300",
  news: "border-sky/25 bg-sky/[0.08] text-sky",
  reddit: "border-orange-400/20 bg-orange-500/[0.08] text-orange-300",
};

type RssCheckpoint = Record<string, unknown>;

interface RssStageRow {
  id: string;
  stage: string;
  rssMb: number | null;
  at: string;
  draftId: number | null;
  reason: string | null;
  passed: boolean;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function parseRssMb(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string") {
    const parsed = Number.parseFloat(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

function rssCheckpoints(value: unknown): RssCheckpoint[] {
  if (Array.isArray(value)) {
    return value
      .map(asRecord)
      .filter((row): row is RssCheckpoint => row !== null);
  }
  const record = asRecord(value);
  if (!record) return [];
  const history = record.stages ?? record.history;
  if (Array.isArray(history)) {
    return history
      .map(asRecord)
      .filter((row): row is RssCheckpoint => row !== null);
  }
  return [record];
}

function stageName(checkpoint: RssCheckpoint): string {
  const value = checkpoint.stage ?? checkpoint.name ?? checkpoint.label;
  return typeof value === "string" && value.trim()
    ? value.trim().replaceAll("_", " ")
    : "v2 rss checkpoint";
}

function checkpointTime(checkpoint: RssCheckpoint, fallback: string): string {
  const value = checkpoint.at ?? checkpoint.created_at;
  return typeof value === "string" && !Number.isNaN(Date.parse(value)) ? value : fallback;
}

function ringPosition(index: number, total: number, radius: number): NodePosition {
  const angle = (index / Math.max(1, total)) * Math.PI * 2 - Math.PI / 2;
  return {
    x: 50 + Math.cos(angle) * radius,
    y: 50 + Math.sin(angle) * radius,
  };
}

function scoreTone(score: number): string {
  if (score >= 85) return "text-emerald-300";
  if (score >= 70) return "text-acid";
  if (score >= 50) return "text-amber-300";
  return "text-red-300";
}

function CheckPill({ label, ok }: { label: string; ok: boolean }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full border px-1.5 py-0.5 text-[9px] font-semibold",
        ok
          ? "border-emerald-300/20 bg-emerald-400/[0.07] text-emerald-300"
          : "border-red-400/20 bg-red-500/[0.07] text-red-300",
      )}
    >
      {ok ? <CheckCircle2 className="h-2.5 w-2.5" /> : <XCircle className="h-2.5 w-2.5" />}
      {label}
    </span>
  );
}

function isToday(iso: string | null | undefined): boolean {
  if (!iso) return false;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return false;
  const now = new Date();
  return (
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate()
  );
}

/** Bow a web thread inward toward the Central Brain instead of a straight line. */
function threadPath(a: NodePosition, b: NodePosition, pull = 0.35): string {
  const mx = (a.x + b.x) / 2;
  const my = (a.y + b.y) / 2;
  const cx = mx + (50 - mx) * pull;
  const cy = my + (50 - my) * pull;
  return `M ${a.x} ${a.y} Q ${cx} ${cy} ${b.x} ${b.y}`;
}

function SpiderGlyph() {
  return (
    <svg viewBox="0 0 72 72" className="cyber-spider h-12 w-12" aria-hidden="true">
      <defs>
        <radialGradient id="cs-thorax" cx="50%" cy="38%" r="62%">
          <stop offset="0%" stopColor="#eafff7" />
          <stop offset="45%" stopColor="#34d399" />
          <stop offset="100%" stopColor="#0e7490" />
        </radialGradient>
        <linearGradient id="cs-abdomen" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="#22d3ee" />
          <stop offset="100%" stopColor="#0b3b44" />
        </linearGradient>
        <linearGradient id="cs-leg" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0%" stopColor="#5eead4" />
          <stop offset="100%" stopColor="#0f766e" />
        </linearGradient>
      </defs>

      <g className="cs-legs" stroke="url(#cs-leg)" strokeWidth="2" fill="none" strokeLinecap="round" strokeLinejoin="round">
        <path className="cs-leg cs-leg-l" d="M30 30 L16 22 L7 11" />
        <path className="cs-leg cs-leg-l" d="M32 34 L14 32 L3 27" />
        <path className="cs-leg cs-leg-l" d="M32 38 L14 40 L3 46" />
        <path className="cs-leg cs-leg-l" d="M30 42 L16 50 L7 61" />
        <path className="cs-leg cs-leg-r" d="M42 30 L56 22 L65 11" />
        <path className="cs-leg cs-leg-r" d="M40 34 L58 32 L69 27" />
        <path className="cs-leg cs-leg-r" d="M40 38 L58 40 L69 46" />
        <path className="cs-leg cs-leg-r" d="M42 42 L56 50 L65 61" />
      </g>

      <ellipse cx="36" cy="45" rx="10" ry="13" fill="url(#cs-abdomen)" stroke="#5eead4" strokeWidth="0.8" opacity="0.92" />
      <ellipse cx="36" cy="29" rx="8.5" ry="9.5" fill="url(#cs-thorax)" stroke="#a7f3d0" strokeWidth="0.8" />
      <circle cx="36" cy="30" r="2.3" fill="#22d3ee" opacity="0.9" />
      <circle className="cs-eye" cx="32.5" cy="26" r="1.8" fill="#eafff7" />
      <circle className="cs-eye" cx="39.5" cy="26" r="1.8" fill="#eafff7" />
    </svg>
  );
}

/**
 * Cyber-spider that crawls from the Central Brain out along the web threads to
 * each niche hub / memory node. Movement is driven by requestAnimationFrame and
 * written straight to the DOM node, so it never re-renders the React tree.
 */
function CyberSpider({ targets }: { targets: NodePosition[] }) {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const element = ref.current;
    if (!element) return;

    const waypoints: NodePosition[] = [];
    for (const target of targets) {
      waypoints.push({ x: 50, y: 50 }, target);
    }
    if (waypoints.length < 2) {
      element.style.left = "50%";
      element.style.top = "50%";
      return;
    }

    let raf = 0;
    let nextIndex = 1;
    let from = waypoints[0];
    let to = waypoints[nextIndex];
    let progress = 0;
    let pauseUntil = 0;
    let last = performance.now();

    const step = (now: number) => {
      const delta = Math.min(64, now - last);
      last = now;

      if (now < pauseUntil) {
        raf = requestAnimationFrame(step);
        return;
      }

      const distance = Math.hypot(to.x - from.x, to.y - from.y) || 1;
      // ~10 viewbox units per second keeps the crawl readable, not frantic.
      progress += (delta / 1000) * (10 / distance);
      const clamped = Math.min(1, progress);
      const eased =
        clamped < 0.5
          ? 2 * clamped * clamped
          : 1 - Math.pow(-2 * clamped + 2, 2) / 2;

      const x = from.x + (to.x - from.x) * eased;
      const y = from.y + (to.y - from.y) * eased;
      const heading = (Math.atan2(to.y - from.y, to.x - from.x) * 180) / Math.PI + 90;

      element.style.left = `${x}%`;
      element.style.top = `${y}%`;
      element.style.transform = `translate(-50%, -50%) rotate(${heading}deg)`;

      if (progress >= 1) {
        progress = 0;
        from = to;
        nextIndex = (nextIndex + 1) % waypoints.length;
        to = waypoints[nextIndex];
        pauseUntil = now + 480;
      }

      raf = requestAnimationFrame(step);
    };

    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [targets]);

  return (
    <div
      ref={ref}
      className="pointer-events-none absolute z-20 h-12 w-12"
      style={{ left: "50%", top: "50%", transform: "translate(-50%, -50%)" }}
    >
      <SpiderGlyph />
    </div>
  );
}

export function BrainController({
  brainMemory,
  controllerLogs,
  drafts,
  ideas,
}: BrainControllerProps) {
  const [selectedNiche, setSelectedNiche] = useState<string | null>(null);
  const [logLimit, setLogLimit] = useState(15);
  const [rssOnly, setRssOnly] = useState(false);
  const filteredLogs = useMemo(() => [...controllerLogs]
    .filter(log => !rssOnly || rssCheckpoints(log.checks.v2_rss_checkpoint).length > 0)
    .sort((a, b) => b.created_at.localeCompare(a.created_at) || b.id - a.id), [controllerLogs, rssOnly]);

  const niches = useMemo(() => {
    const map = new Map<string, BrainMemory[]>();
    for (const memory of brainMemory) {
      const key = memory.niche || "general";
      const rows = map.get(key) ?? [];
      rows.push(memory);
      map.set(key, rows);
    }
    return [...map.entries()]
      .map(([niche, rows]) => ({
        niche,
        rows,
        best: rows.reduce((max, row) => Math.max(max, row.performance_score), 0),
      }))
      .sort((a, b) => b.best - a.best)
      .slice(0, 6);
  }, [brainMemory]);

  const recentMemories = useMemo(() => {
    const rows = selectedNiche
      ? brainMemory.filter((memory) => (memory.niche || "general") === selectedNiche)
      : brainMemory;
    return [...rows].sort((a, b) => b.created_at.localeCompare(a.created_at)).slice(0, 10);
  }, [brainMemory, selectedNiche]);

  const topHooks = useMemo(
    () =>
      [...brainMemory]
        .filter((memory) => memory.winning_hook)
        .sort((a, b) => b.performance_score - a.performance_score)
        .slice(0, 5),
    [brainMemory],
  );

  const draftTitle = useMemo(() => {
    const map = new Map<number, string>();
    for (const draft of drafts) map.set(draft.id, draft.title);
    return map;
  }, [drafts]);

  const passed = controllerLogs.filter((log) => log.passed).length;
  const blocked = controllerLogs.filter((log) => !log.passed).length;
  const avgScore = controllerLogs.length
    ? Math.round(
        controllerLogs.reduce((sum, log) => sum + log.quality_score, 0) /
          controllerLogs.length,
      )
    : 0;

  const memoryNodes = useMemo(() => {
    const rows = selectedNiche
      ? brainMemory.filter((memory) => (memory.niche || "general") === selectedNiche)
      : brainMemory;
    return rows.slice(0, 8);
  }, [brainMemory, selectedNiche]);

  const spiderTargets = useMemo(() => {
    const hubs = niches.map((_, index) => ringPosition(index, niches.length, 31));
    const memories = memoryNodes.map((_, index) =>
      ringPosition(index, Math.max(1, memoryNodes.length), 45),
    );
    return [...hubs, ...memories];
  }, [niches, memoryNodes]);

  const funnel = useMemo(() => {
    const scannedToday = ideas.filter((idea) => isToday(idea.created_at)).length;
    const shortlisted = ideas.filter(
      (idea) => idea.status === "queued" || idea.status === "processing",
    ).length;
    const qaPassedToday = controllerLogs.filter(
      (log) => log.passed && isToday(log.created_at),
    ).length;
    return {
      scannedToday,
      shortlisted: Math.min(shortlisted, 5),
      qaPassedToday,
    };
  }, [ideas, controllerLogs]);

  const rssStages = useMemo<RssStageRow[]>(() => {
    const rows: RssStageRow[] = [];
    const chronological = [...controllerLogs].sort((a, b) =>
      a.created_at.localeCompare(b.created_at),
    );
    for (const log of chronological) {
      rssCheckpoints(log.checks.v2_rss_checkpoint).forEach((checkpoint, index) => {
        rows.push({
          id: `${log.id}-${index}`,
          stage: stageName(checkpoint),
          rssMb: parseRssMb(checkpoint.rss_mb ?? checkpoint.rss ?? checkpoint.memory_mb),
          at: checkpointTime(checkpoint, log.created_at),
          draftId: log.draft_id,
          reason: log.reason,
          passed: log.passed,
        });
      });
    }
    return rows.reverse().slice(0, 12);
  }, [controllerLogs]);

  const rssFailures = useMemo(
    () => controllerLogs.filter((log) => !log.passed && log.reason).slice(0, 5),
    [controllerLogs],
  );

  return (
    <div className="animate-rise">
      <PageHeading
        eyebrow="Brain & Controller"
        title={
          <>
            The studio&apos;s <span className="text-acid">nervous system.</span>
          </>
        }
        description="The Central Brain remembers every produced topic and winning hook so the scout never repeats itself. The QA Controller inspects every render before it can be approved or scheduled."
        actions={
          <div className="flex flex-wrap items-center gap-2 text-[10px]">
            <span className="flex items-center gap-1.5 rounded-full border border-emerald-300/20 bg-emerald-400/[0.06] px-2.5 py-1.5 font-semibold text-emerald-300">
              <CheckCircle2 className="h-3 w-3" />
              {passed} passed
            </span>
            <span className="flex items-center gap-1.5 rounded-full border border-red-400/20 bg-red-500/[0.06] px-2.5 py-1.5 font-semibold text-red-300">
              <XCircle className="h-3 w-3" />
              {blocked} blocked
            </span>
            <span className="flex items-center gap-1.5 rounded-full border border-acid/20 bg-acid/[0.06] px-2.5 py-1.5 font-semibold text-acid">
              <Activity className="h-3 w-3" />
              avg {avgScore}/100
            </span>
          </div>
        }
      />

      <section className="panel relative mb-6 overflow-hidden">
        <div className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-emerald-300/60 to-transparent" />
        <div className="flex flex-col gap-3 p-3.5 sm:flex-row sm:items-stretch">
          {[
            {
              icon: <ScanLine className="h-5 w-5" />,
              label: "Scanned Today",
              value: funnel.scannedToday,
              suffix: "YouTube · Google News · Reddit",
              tone: "text-cyan-300",
              ring: "border-cyan-300/25 bg-cyan-400/[0.07]",
            },
            {
              icon: <ListFilter className="h-5 w-5" />,
              label: "Shortlisted Top 5",
              value: funnel.shortlisted,
              suffix: "highest story scores queued",
              tone: "text-emerald-300",
              ring: "border-emerald-300/25 bg-emerald-400/[0.07]",
            },
            {
              icon: <ShieldCheck className="h-5 w-5" />,
              label: "QA Passed",
              value: funnel.qaPassedToday,
              suffix: "cleared the Manager Agent today",
              tone: "text-acid",
              ring: "border-acid/25 bg-acid/[0.07]",
            },
          ].map((stage, index) => (
            <Fragment key={stage.label}>
              {index > 0 ? (
                <div className="hidden items-center px-1 sm:flex">
                  <ArrowRight className="h-4 w-4 text-white/20" />
                </div>
              ) : null}
              <div className="flex flex-1 items-center gap-3 rounded-xl border border-white/[0.06] bg-black/20 px-3 py-2.5">
                <div
                  className={cn(
                    "grid h-10 w-10 shrink-0 place-items-center rounded-xl border",
                    stage.ring,
                    stage.tone,
                  )}
                >
                  {stage.icon}
                </div>
                <div className="min-w-0">
                  <p className="label mb-0.5">{stage.label}</p>
                  <span
                    suppressHydrationWarning
                    className={cn(
                      "text-2xl font-extrabold leading-none tracking-tight",
                      stage.tone,
                    )}
                  >
                    {formatNumber(stage.value)}
                  </span>
                  <p className="mt-1 truncate text-[9px] text-white/30">{stage.suffix}</p>
                </div>
              </div>
            </Fragment>
          ))}
        </div>
        <div className="h-1 w-full overflow-hidden bg-white/[0.03]">
          <div className="funnel-flow h-full w-full" />
        </div>
      </section>

      <div className="mb-6 grid gap-3 sm:grid-cols-3">
        {[
          {
            label: "Memory nodes",
            value: formatNumber(brainMemory.length),
            suffix: `${niches.length} active niche${niches.length === 1 ? "" : "s"}`,
            icon: <Brain className="h-4 w-4" />,
          },
          {
            label: "QA inspections",
            value: formatNumber(controllerLogs.length),
            suffix: "manager agent audits",
            icon: <ShieldCheck className="h-4 w-4" />,
          },
          {
            label: "Best hook score",
            value: topHooks[0] ? `${topHooks[0].performance_score}` : "—",
            suffix: topHooks[0] ? truncate(topHooks[0].niche, 26) : "no memory yet",
            icon: <Sparkles className="h-4 w-4" />,
          },
        ].map((stat) => (
          <div key={stat.label} className="panel flex items-center justify-between gap-4 px-4 py-3.5">
            <div>
              <p className="label mb-1">{stat.label}</p>
              <p className="text-xl font-bold tracking-tight text-white/90">{stat.value}</p>
              <p className="mt-0.5 text-[10px] text-white/30">{stat.suffix}</p>
            </div>
            <div className="grid h-9 w-9 place-items-center rounded-xl border border-white/[0.07] bg-white/[0.025] text-acid">
              {stat.icon}
            </div>
          </div>
        ))}
      </div>

      <section className="panel mb-6 overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.06] px-4 py-3.5">
          <div>
            <h2 className="flex items-center gap-2 text-sm font-semibold text-white/85">
              <Activity className="h-4 w-4 text-cyan-300" />
              V2_RSS memory trace
            </h2>
            <p className="mt-0.5 text-[10px] text-white/30">
              Stage-by-stage VmRSS readings from controller logs. Unreported values stay blank — never invented.
            </p>
          </div>
          <span className="flex items-center gap-1.5 rounded-full border border-cyan-300/15 bg-cyan-400/[0.05] px-2.5 py-1 text-[9px] font-semibold text-cyan-100/75">
            <span className="h-1 w-1 animate-pulseSoft rounded-full bg-cyan-300" />
            {rssStages.length} checkpoints
          </span>
        </div>

        {rssStages.length === 0 ? (
          <div className="px-4 py-5 text-[11px] text-white/35">
            No V2_RSS checkpoint has been recorded yet. New render stages will appear here automatically.
          </div>
        ) : (
          <div className="grid gap-px bg-white/[0.05] sm:grid-cols-2 xl:grid-cols-3">
            {rssStages.map((stage) => (
              <div key={stage.id} className="bg-[#0d1118]/85 px-4 py-3">
                <div className="flex items-center justify-between gap-2">
                  <p className="truncate text-[11px] font-semibold text-white/75">{stage.stage}</p>
                  <span className="font-mono text-[11px] tabular-nums text-cyan-200">
                    {stage.rssMb === null ? "n/a" : `${stage.rssMb.toFixed(1)} MB`}
                  </span>
                </div>
                <p className="mt-1 text-[9px] text-white/25">
                  {stage.draftId ? `Draft #${stage.draftId}` : "Untracked render"} ·{" "}
                  <span suppressHydrationWarning>{timeAgo(stage.at)}</span>
                </p>
                {stage.reason ? (
                  <p className={cn(
                    "mt-1.5 line-clamp-2 text-[9px] leading-relaxed",
                    stage.passed ? "text-white/30" : "text-red-300/65",
                  )}>
                    {truncate(stage.reason, 160)}
                  </p>
                ) : null}
              </div>
            ))}
          </div>
        )}

        {rssFailures.length ? (
          <div className="border-t border-white/[0.06] bg-red-500/[0.03] px-4 py-3">
            <p className="label mb-2 text-red-200/60">Latest V2 block reasons</p>
            <ul className="space-y-1.5">
              {rssFailures.map((log) => (
                <li key={log.id} className="flex gap-2 text-[10px] leading-relaxed text-red-100/60">
                  <XCircle className="mt-0.5 h-3 w-3 shrink-0 text-red-300/70" />
                  <span>
                    <span className="text-white/35">
                      {log.draft_id ? `Draft #${log.draft_id}: ` : "Untracked: "}
                    </span>
                    {truncate(log.reason ?? "", 220)}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </section>

      <div className="grid gap-6 xl:grid-cols-[1.15fr_1fr]">
        <section className="panel overflow-hidden">
          <div className="flex items-center justify-between border-b border-white/[0.06] px-4 py-3.5">
            <div>
              <h2 className="flex items-center gap-2 text-sm font-semibold text-white/85">
                <Brain className="h-4 w-4 text-acid" />
                Central Brain network
              </h2>
              <p className="mt-0.5 text-[10px] text-white/30">
                Click a niche to inspect its memory nodes and hooks
              </p>
            </div>
            {selectedNiche ? (
              <button
                type="button"
                onClick={() => setSelectedNiche(null)}
                className="rounded-full border border-white/[0.08] bg-white/[0.03] px-2.5 py-1 text-[9px] font-semibold text-white/45 transition hover:text-white/80"
              >
                Reset view
              </button>
            ) : null}
          </div>

          {brainMemory.length === 0 ? (
            <div className="p-5">
              <EmptyState
                icon={<Brain className="h-6 w-6" />}
                title="No concepts remembered yet"
                description="Once the producer renders its first QA-passed Short, the Central Brain will map the niche, topic and winning hook here."
              />
            </div>
          ) : (
            <div className="relative h-[420px] overflow-hidden">
              <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(circle_at_50%_50%,rgba(200,255,63,0.06),transparent_62%)]" />

              <svg
                className="absolute inset-0 h-full w-full"
                viewBox="0 0 100 100"
                preserveAspectRatio="none"
                aria-hidden="true"
              >
                <defs>
                  <filter id="web-glow" x="-30%" y="-30%" width="160%" height="160%">
                    <feGaussianBlur stdDeviation="1.2" result="glow" />
                    <feMerge>
                      <feMergeNode in="glow" />
                      <feMergeNode in="SourceGraphic" />
                    </feMerge>
                  </filter>
                </defs>

                {[15, 24, 34].map((radius) => (
                  <circle
                    key={`web-ring-${radius}`}
                    cx="50"
                    cy="50"
                    r={radius}
                    fill="none"
                    stroke="rgba(94,234,212,0.06)"
                    strokeWidth="1"
                    strokeDasharray="2 5"
                    vectorEffect="non-scaling-stroke"
                  />
                ))}

                {niches.map((entry, index) => {
                  const a = ringPosition(index, niches.length, 31);
                  const b = ringPosition((index + 1) % niches.length, niches.length, 31);
                  return (
                    <path
                      key={`webbing-${entry.niche}`}
                      d={threadPath(a, b)}
                      fill="none"
                      stroke="rgba(94,234,212,0.10)"
                      strokeWidth="1"
                      strokeDasharray="2 4"
                      vectorEffect="non-scaling-stroke"
                      className="web-thread"
                    />
                  );
                })}

                {niches.map((entry, index) => {
                  const position = ringPosition(index, niches.length, 31);
                  const active = selectedNiche === entry.niche;
                  return (
                    <line
                      key={`niche-line-${entry.niche}`}
                      x1="50"
                      y1="50"
                      x2={position.x}
                      y2={position.y}
                      stroke={active ? "rgba(200,255,63,0.6)" : "rgba(94,234,212,0.2)"}
                      strokeWidth={active ? 1.8 : 1}
                      strokeDasharray="3 3"
                      vectorEffect="non-scaling-stroke"
                      className="web-thread"
                      filter={active ? "url(#web-glow)" : undefined}
                    />
                  );
                })}

                {memoryNodes.map((memory, index) => {
                  const position = ringPosition(index, Math.max(1, memoryNodes.length), 45);
                  return (
                    <line
                      key={`memory-line-${memory.id}`}
                      x1="50"
                      y1="50"
                      x2={position.x}
                      y2={position.y}
                      stroke="rgba(34,211,238,0.10)"
                      strokeWidth="1"
                      vectorEffect="non-scaling-stroke"
                    />
                  );
                })}
              </svg>

              <div className="absolute left-1/2 top-1/2 z-10 -translate-x-1/2 -translate-y-1/2">
                <div className="relative grid h-28 w-28 place-items-center rounded-full border border-acid/30 bg-[#11150f] shadow-[0_0_60px_-10px_rgba(200,255,63,0.45)]">
                  <span className="absolute inset-0 animate-pulseSoft rounded-full border border-acid/20" />
                  <div className="text-center">
                    <Brain className="mx-auto h-6 w-6 text-acid" />
                    <p className="mt-1 text-[10px] font-bold text-white/85">Central</p>
                    <p className="text-[9px] tracking-[0.16em] text-acid/70">BRAIN</p>
                  </div>
                </div>
              </div>

              <CyberSpider targets={spiderTargets} />

              {niches.map((entry, index) => {
                const position = ringPosition(index, niches.length, 31);
                const active = selectedNiche === entry.niche;
                return (
                  <button
                    key={`niche-${entry.niche}`}
                    type="button"
                    onClick={() => setSelectedNiche(active ? null : entry.niche)}
                    style={{ left: `${position.x}%`, top: `${position.y}%` }}
                    className={cn(
                      "absolute z-10 -translate-x-1/2 -translate-y-1/2 rounded-xl border px-2.5 py-1.5 text-center backdrop-blur-sm transition",
                      active
                        ? "border-acid/45 bg-acid/[0.12] text-acid shadow-[0_0_24px_-6px_rgba(200,255,63,0.5)]"
                        : "border-white/10 bg-[#0d1014]/95 text-white/60 hover:border-white/20 hover:text-white/85",
                    )}
                  >
                    <span
                      aria-hidden="true"
                      className="node-pulse pointer-events-none absolute inset-0 rounded-xl"
                      style={{ animationDelay: `${index * 0.45}s` }}
                    />
                    <p className="max-w-[112px] truncate text-[10px] font-semibold">
                      {truncate(entry.niche, 18)}
                    </p>
                    <p className="text-[8px] text-white/30">
                      {entry.rows.length} memories · {entry.best} pts
                    </p>
                  </button>
                );
              })}

              {memoryNodes.map((memory, index) => {
                const position = ringPosition(index, Math.max(1, memoryNodes.length), 45);
                return (
                  <div
                    key={`memory-${memory.id}`}
                    style={{ left: `${position.x}%`, top: `${position.y}%` }}
                    title={memory.topic_summary}
                    className="absolute z-[5] flex -translate-x-1/2 -translate-y-1/2 items-center gap-1.5 rounded-full border border-white/[0.08] bg-[#0b0d11]/95 px-2 py-1"
                  >
                    <span
                      className={cn(
                        "h-1.5 w-1.5 rounded-full",
                        memory.performance_score >= 70
                          ? "bg-acid"
                          : memory.performance_score >= 50
                            ? "bg-amber-300"
                            : "bg-white/30",
                      )}
                    />
                    <span className="max-w-[104px] truncate text-[8px] text-white/45">
                      {truncate(memory.topic_summary, 20)}
                    </span>
                  </div>
                );
              })}
            </div>
          )}

          <div className="flex flex-wrap items-center gap-3 border-t border-white/[0.06] bg-black/15 px-4 py-2.5 text-[9px] text-white/25">
            <span className="flex items-center gap-1.5">
              <CircleDot className="h-2.5 w-2.5 text-acid" /> memory node
            </span>
            <span className="flex items-center gap-1.5">
              <Zap className="h-2.5 w-2.5 text-amber-300" /> niche hub
            </span>
            <span className="flex items-center gap-1.5">
              <span className="h-1.5 w-1.5 animate-pulseSoft rounded-full bg-cyan-300" /> cyber-spider
            </span>
            <span className="ml-auto">{brainMemory.length} concepts remembered</span>
          </div>
        </section>

        <div className="space-y-4">
          <section className="panel overflow-hidden">
            <div className="flex items-center justify-between border-b border-white/[0.06] px-4 py-3.5">
              <div>
                <h2 className="flex items-center gap-2 text-sm font-semibold text-white/85">
                  <TrendingUp className="h-4 w-4 text-acid" />
                  Recent memory
                </h2>
                <p className="mt-0.5 text-[10px] text-white/30">
                  {selectedNiche ? `Niche · ${selectedNiche}` : "Every niche, newest first"}
                </p>
              </div>
              <span className="chip border-white/[0.07] bg-white/[0.03] text-white/40">
                {recentMemories.length}
              </span>
            </div>
            {recentMemories.length === 0 ? (
              <div className="px-4 py-8 text-center text-xs text-white/30">
                No memory for this niche yet.
              </div>
            ) : (
              <div className="divide-y divide-white/[0.05]">
                {recentMemories.map((memory) => (
                  <div key={memory.id} className="px-4 py-3">
                    <div className="flex items-start justify-between gap-2">
                      <p className="min-w-0 flex-1 text-[11px] font-semibold leading-snug text-white/75">
                        {truncate(memory.topic_summary, 96)}
                      </p>
                      <span className={cn("shrink-0 text-[11px] font-bold", scoreTone(memory.performance_score))}>
                        {memory.performance_score}
                      </span>
                    </div>
                    {memory.winning_hook ? (
                      <p className="mt-1 text-[10px] italic leading-relaxed text-white/35">
                        “{truncate(memory.winning_hook, 120)}”
                      </p>
                    ) : null}
                    <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[9px] text-white/25">
                      <span className={cn("rounded border px-1.5 py-0.5 font-semibold", SOURCE_TONE[memory.source_type])}>
                        {SOURCE_TYPE_LABEL[memory.source_type]}
                      </span>
                      <span>{memory.niche}</span>
                      <span className="text-white/10">·</span>
                      <span suppressHydrationWarning>{timeAgo(memory.created_at)}</span>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>

          <section className="panel overflow-hidden">
            <div className="border-b border-white/[0.06] px-4 py-3.5">
              <h2 className="flex items-center gap-2 text-sm font-semibold text-white/85">
                <Sparkles className="h-4 w-4 text-acid" />
                Winning hooks
              </h2>
              <p className="mt-0.5 text-[10px] text-white/30">
                Fed back into the LLM as niche guidance
              </p>
            </div>
            {topHooks.length === 0 ? (
              <div className="px-4 py-8 text-center text-xs text-white/30">
                Hooks appear after the first produced concept.
              </div>
            ) : (
              <ol className="divide-y divide-white/[0.05]">
                {topHooks.map((memory, index) => (
                  <li key={`hook-${memory.id}`} className="flex gap-3 px-4 py-3">
                    <span className="mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-md border border-white/[0.08] bg-white/[0.03] text-[9px] font-bold text-white/40">
                      {index + 1}
                    </span>
                    <div className="min-w-0 flex-1">
                      <p className="text-[11px] leading-relaxed text-white/60">
                        {truncate(memory.winning_hook ?? "", 150)}
                      </p>
                      <p className="mt-1 text-[9px] text-white/25">
                        {memory.niche} · {memory.performance_score}/100
                      </p>
                    </div>
                  </li>
                ))}
              </ol>
            )}
          </section>
        </div>
      </div>

      <section className="panel mt-6 overflow-hidden">
        <div className="flex items-center justify-between border-b border-white/[0.06] px-4 py-3.5">
          <div>
            <h2 className="flex items-center gap-2 text-sm font-semibold text-white/85">
              <ShieldCheck className="h-4 w-4 text-acid" />
              QA Controller feed
            </h2>
            <p className="mt-0.5 text-[10px] text-white/30">
              Every render is inspected before approval, scheduling or upload
            </p>
          </div>
          <span className="flex items-center gap-1.5 rounded-full border border-acid/20 bg-acid/[0.06] px-2.5 py-1 text-[9px] font-semibold text-acid">
            <span className="h-1 w-1 animate-pulseSoft rounded-full bg-acid" />
            LIVE
          </span>
        </div>

        <div className="flex items-center justify-between gap-3 border-b border-white/[0.06] px-4 py-3">
          <span className="text-[10px] text-white/40">Latest {Math.min(logLimit, filteredLogs.length)} of {filteredLogs.length} entries</span>
          <button type="button" aria-pressed={rssOnly} className="btn-ghost text-[11px]" onClick={() => { setRssOnly(value => !value); setLogLimit(15); }}>Show RSS only {rssOnly ? "· On" : "· Off"}</button>
        </div>
        {filteredLogs.length === 0 ? (
          <div className="p-5">
            <EmptyState
              icon={<ShieldCheck className="h-6 w-6" />}
              title={rssOnly ? "No RSS checkpoints yet" : "No inspections yet"}
              description="The Manager Agent runs immediately after FFmpeg finishes. Pass/fail checks, quality scores and block reasons will stream here."
            />
          </div>
        ) : (
          <div className="max-h-[640px] overflow-y-auto overscroll-contain divide-y divide-white/[0.05]" tabIndex={0} role="region" aria-label="Controller log entries">
            {filteredLogs.slice(0, logLimit).map((log) => {
              const checkpoints = rssCheckpoints(log.checks.v2_rss_checkpoint);
              if (checkpoints.length) return (
                <div key={log.id} className="px-4 py-3 text-[11px]">
                  <span className="font-semibold text-cyan-200">RSS checkpoint</span>
                  <span className="ml-2 text-[9px] text-white/30" suppressHydrationWarning>{timeAgo(log.created_at)}</span>
                  {checkpoints.map((cp, index) => {
                    const rss = parseRssMb(cp.rss_mb ?? cp.rss ?? cp.memory_mb);
                    return <p key={index} className="mt-1 text-white/60">{stageName(cp)} · {rss === null ? "Memory unreported" : `${rss.toFixed(1)} MB`}</p>;
                  })}
                </div>
              );
              const hookStrength = Number(log.checks.hook_strength ?? 0);
              return (
                <div key={log.id} className="flex flex-col gap-3 px-4 py-3.5 sm:flex-row sm:items-start">
                  <div
                    className={cn(
                      "grid h-9 w-9 shrink-0 place-items-center rounded-xl border",
                      log.passed
                        ? "border-emerald-300/20 bg-emerald-400/[0.07] text-emerald-300"
                        : "border-red-400/20 bg-red-500/[0.07] text-red-300",
                    )}
                  >
                    {log.passed ? <CheckCircle2 className="h-4 w-4" /> : <XCircle className="h-4 w-4" />}
                  </div>

                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={cn(
                          "rounded-full border px-2 py-0.5 text-[9px] font-bold",
                          log.passed
                            ? "border-emerald-300/20 bg-emerald-400/[0.07] text-emerald-300"
                            : "border-red-400/20 bg-red-500/[0.07] text-red-300",
                        )}
                      >
                        {log.passed ? "PASSED" : "BLOCKED"}
                      </span>
                      <span className={cn("text-[11px] font-bold", scoreTone(log.quality_score))}>
                        {log.quality_score}/100
                      </span>
                      <span className="text-[9px] text-white/25">
                        hook {hookStrength}/100
                      </span>
                      <span className="text-[9px] text-white/20" suppressHydrationWarning>
                        {timeAgo(log.created_at)}
                      </span>
                    </div>

                    <p className="mt-1 text-[11px] font-semibold leading-snug text-white/70">
                      {log.draft_id && draftTitle.has(log.draft_id)
                        ? truncate(draftTitle.get(log.draft_id) ?? "", 96)
                        : log.draft_id
                          ? `Draft #${log.draft_id}`
                          : "Untracked render"}
                    </p>

                    <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                      {CHECK_LABELS.map(([key, label]) => (
                        <CheckPill key={key} label={label} ok={Boolean(log.checks[key])} />
                      ))}
                    </div>

                    {log.reason ? (
                      <p
                        className={cn(
                          "mt-1.5 flex items-start gap-1.5 text-[10px] leading-relaxed",
                          log.passed ? "text-white/35" : "text-red-300/75",
                        )}
                      >
                        <Clock3 className="mt-0.5 h-2.5 w-2.5 shrink-0" />
                        {log.reason}
                      </p>
                    ) : null}
                  </div>
                </div>
              );
            })}
          </div>
        )}
        {logLimit < filteredLogs.length ? <div className="border-t border-white/[0.06] px-4 py-3"><button type="button" className="btn-ghost text-[11px]" onClick={() => setLogLimit(limit => limit + 15)}>Load more</button></div> : null}
      </section>
    </div>
  );
}
