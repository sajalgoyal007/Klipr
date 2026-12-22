"use client";

import { useMemo, useState } from "react";
import { CalendarDays, CheckCircle2, ChevronDown, Clock3, Radio, Rocket, Sparkles } from "lucide-react";
import { CopyRow, TactileToggle } from "@/components/cinema";
import { cn } from "@/lib/utils";
import { dayKeyUTC, normalizeSlots, slotTimeUTC } from "@/lib/schedule";
import type { Draft, PublicSettings } from "@/lib/types";

interface ScheduleGridProps {
  settings: PublicSettings;
  drafts: Draft[];
  nowISO: string;
  onOpenDrafts: () => void;
  onToggleAutoPublish?: (next: boolean) => void;
  autoPublishBusy?: boolean;
}

type CellKind = "posted" | "scheduledAuto" | "scheduled" | "waiting";

interface CellEntry {
  draft: Draft;
  kind: CellKind;
}

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const IST_SLOTS = ["07:00", "13:00", "19:00"];

const KIND_STYLE: Record<CellKind, string> = {
  posted: "border-kodak/25 bg-kodak/[0.09] text-teal-200/90",
  scheduledAuto: "border-solar/25 bg-solar/[0.09] text-amber-100/90",
  scheduled: "border-sky-300/20 bg-sky-400/[0.08] text-sky-200/90",
  waiting: "border-amber-300/20 bg-amber-300/[0.07] text-amber-200/90",
};
const KIND_LABEL: Record<CellKind, string> = {
  posted: "Posted",
  scheduledAuto: "Auto-scheduled",
  scheduled: "Scheduled",
  waiting: "Waiting OK",
};

function startOfWeekUTC(base: Date): Date {
  const start = new Date(Date.UTC(base.getUTCFullYear(), base.getUTCMonth(), base.getUTCDate()));
  const offset = (start.getUTCDay() + 6) % 7;
  start.setUTCDate(start.getUTCDate() - offset);
  return start;
}

function addDaysUTC(base: Date, days: number): Date {
  const next = new Date(base);
  next.setUTCDate(next.getUTCDate() + days);
  return next;
}

function formatWeekRange(start: Date): string {
  const end = addDaysUTC(start, 6);
  const sameMonth = start.getUTCMonth() === end.getUTCMonth();
  const month = new Intl.DateTimeFormat("en-US", { month: "short", timeZone: "UTC" });
  const monthDay = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
  if (sameMonth) return `${month.format(start)} ${start.getUTCDate()}–${end.getUTCDate()}`;
  return `${monthDay.format(start)} – ${monthDay.format(end)}`;
}

function shortTitle(title: string): string {
  const clean = title.replace(/^#+\s*/, "").trim();
  return clean.length > 30 ? `${clean.slice(0, 29).trimEnd()}…` : clean;
}

function kindForDraft(draft: Draft, autoPublish: boolean): CellKind | null {
  if (draft.status === "posted") return "posted";
  if (draft.status === "scheduled") return autoPublish ? "scheduledAuto" : "scheduled";
  if (draft.status === "approved") return "scheduled";
  if (draft.status === "waiting_ok") return "waiting";
  return null;
}

function istClock(now: Date): { minutes: number; dateKey: string } {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(now);
  const get = (type: string) => parts.find((p) => p.type === type)?.value ?? "00";
  return {
    minutes: Number(get("hour")) % 24 * 60 + Number(get("minute")),
    dateKey: `${get("year")}-${get("month")}-${get("day")}`,
  };
}

function istDateKey(iso: string): string {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date(iso));
  const get = (type: string) => parts.find((p) => p.type === type)?.value ?? "00";
  return `${get("year")}-${get("month")}-${get("day")}`;
}

function istTime(iso: string): string {
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(iso));
}

export function AutopilotGrid({
  settings,
  drafts,
  nowISO,
  onOpenDrafts,
  onToggleAutoPublish,
  autoPublishBusy = false,
}: ScheduleGridProps) {
  const now = useMemo(() => new Date(nowISO), [nowISO]);
  const [weekOffset, setWeekOffset] = useState(0);
  const [calendarOpen, setCalendarOpen] = useState(false);
  const slots = useMemo(() => normalizeSlots(settings.posting_slots), [settings.posting_slots]);
  const weekStart = useMemo(() => addDaysUTC(startOfWeekUTC(now), weekOffset * 7), [now, weekOffset]);
  const days = useMemo(() => Array.from({ length: 7 }, (_, i) => addDaysUTC(weekStart, i)), [weekStart]);

  const { clock, todayPosts } = useMemo(() => {
    const clock = istClock(now);
    const todayPosts = drafts.filter((d) => d.status === "posted" && (d.published_at || d.scheduled_for) && istDateKey(d.published_at || d.scheduled_for!) === clock.dateKey);
    return { clock, todayPosts };
  }, [now, drafts]);

  const nextSlot = IST_SLOTS.find((slot) => {
    const [h, m] = slot.split(":").map(Number);
    return h * 60 + m > clock.minutes;
  });

  const slotStates = IST_SLOTS.map((slot) => {
    const [h, m] = slot.split(":").map(Number);
    const slotMin = h * 60 + m;
    const posted = todayPosts.find((d) => {
      const stamp = d.published_at || d.scheduled_for;
      return stamp && istTime(stamp) === slot;
    });
    const status: "posted" | "next" | "open" = posted ? "posted" : slot === nextSlot ? "next" : "open";
    return { slot, status, draft: posted ?? null };
  });

  const entries = useMemo(() => {
    const map = new Map<string, CellEntry>();
    for (const draft of drafts) {
      const kind = kindForDraft(draft, settings.auto_publish);
      if (!kind) continue;
      const when = draft.scheduled_for ? new Date(draft.scheduled_for) : null;
      if (!when) continue;
      const key = `${dayKeyUTC(when)}|${String(when.getUTCHours()).padStart(2, "0")}:${String(when.getUTCMinutes()).padStart(2, "0")}`;
      const existing = map.get(key);
      if (!existing || new Date(draft.created_at).getTime() > new Date(existing.draft.created_at).getTime()) {
        map.set(key, { draft, kind });
      }
    }
    return map;
  }, [drafts, settings.auto_publish]);

  const todayKey = dayKeyUTC(now);
  const keepAwakeCmd = "GET|HEAD https://klipr-engine.onrender.com/health  (every ≤14 min, public)";
  const autopilotCmd = "POST https://klipr-engine.onrender.com/autopilot  ·  Content-Type: application/json  ·  Body: {}";

  return (
    <div className="min-w-0 space-y-5">
      {/* IST Daily Slots */}
      <section className="glass rounded-[26px] p-5 sm:p-6">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <p className="font-mono text-[10px] uppercase tracking-[0.22em] text-solar/80">Daily Cadence · IST</p>
            <h2 className="mt-2 text-[20px] font-semibold tracking-tight text-white">
              Autopilot <span className="font-serif-edit font-normal italic text-amber-100/90">Slots</span>
            </h2>
          </div>
          <span className="inline-flex items-center gap-2 rounded-full border border-white/[0.09] bg-white/[0.035] px-3 py-1.5 font-mono text-[10px] text-white/60">
            <Clock3 className="h-3 w-3 text-solar" /> {clock.dateKey} · Asia/Kolkata
          </span>
        </div>

        <div className="mt-5 grid gap-3 sm:grid-cols-3">
          {slotStates.map(({ slot, status, draft }) => (
            <div
              key={slot}
              className={cn(
                "relative overflow-hidden rounded-[20px] border p-4 transition-all",
                status === "posted"
                  ? "border-kodak/30 bg-gradient-to-br from-kodak/[0.12] to-transparent shadow-[0_0_32px_-18px_rgba(20,184,166,0.75)]"
                  : status === "next"
                    ? "border-solar/35 bg-gradient-to-br from-solar/[0.13] via-coral/[0.05] to-transparent shadow-[0_0_36px_-16px_rgba(245,158,11,0.75)]"
                    : "border-white/[0.09] bg-white/[0.025]",
              )}
            >
              <div className="absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-white/25 to-transparent" />
              <div className="flex items-center justify-between gap-2">
                <p className="font-mono text-[20px] font-semibold tracking-tight text-white tabular-nums">{slot}</p>
                <span className={cn("inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[9px] font-semibold uppercase tracking-[0.1em]", status === "posted" ? "border-kodak/30 bg-kodak/[0.12] text-teal-200" : status === "next" ? "border-solar/35 bg-solar/[0.14] text-amber-200" : "border-white/[0.09] bg-white/[0.03] text-white/45")}>
                  {status === "posted" ? <CheckCircle2 className="h-3 w-3" /> : status === "next" ? <Sparkles className="h-3 w-3" /> : <span className="h-1.5 w-1.5 rounded-full bg-white/30" />}
                  {status}
                </span>
              </div>
              <p className="mt-1 font-mono text-[10px] text-white/40">IST · {slot === "07:00" ? "Morning" : slot === "13:00" ? "Afternoon" : "Evening"}</p>
              {draft ? (
                <button type="button" onClick={onOpenDrafts} className="mt-3 block w-full truncate text-left text-[11px] font-medium text-white/80 hover:text-white">
                  {shortTitle(draft.title)}
                </button>
              ) : (
                <p className="mt-3 text-[11px] text-white/35">{status === "next" ? "Next screened release" : "Slot open"}</p>
              )}
            </div>
          ))}
        </div>

        <div className="mt-4">
          <button
            type="button"
            onClick={() => setCalendarOpen((v) => !v)}
            className="inline-flex items-center gap-2 rounded-full border border-white/[0.09] bg-white/[0.03] px-3.5 py-2 text-[11px] font-medium text-white/65 transition hover:bg-white/[0.06] hover:text-white"
          >
            <CalendarDays className="h-3.5 w-3.5" />
            Full Week Calendar (UTC)
            <ChevronDown className={cn("h-3.5 w-3.5 transition-transform", calendarOpen && "rotate-180")} />
          </button>
        </div>

        {calendarOpen ? (
          <div className="mt-4 animate-rise">
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono text-[10px] text-white/35">{slots.join(", ")} UTC</span>
              <div className="flex items-center gap-2">
                <button type="button" onClick={() => setWeekOffset((v) => v - 1)} className="inline-flex h-7 w-7 items-center justify-center rounded-full border border-white/[0.08] bg-white/[0.03] text-white/60 hover:text-white">‹</button>
                <span className="min-w-[120px] text-center font-mono text-[11px] text-white/65 tabular-nums">{formatWeekRange(weekStart)}</span>
                <button type="button" onClick={() => setWeekOffset((v) => v + 1)} className="inline-flex h-7 w-7 items-center justify-center rounded-full border border-white/[0.08] bg-white/[0.03] text-white/60 hover:text-white">›</button>
              </div>
            </div>
            <div className="mt-3 overflow-x-auto thin-scrollbar">
              <div className="min-w-[700px]">
                <div className="grid grid-cols-[64px_repeat(7,minmax(0,1fr))] gap-1.5">
                  <div />
                  {days.map((day, index) => {
                    const key = dayKeyUTC(day);
                    const isToday = key === todayKey;
                    return (
                      <div key={key} className={cn("rounded-xl border px-2 py-1.5 text-center", isToday ? "border-solar/30 bg-solar/[0.06]" : "border-white/[0.06] bg-white/[0.015]")}>
                        <p className={cn("font-mono text-[9px]", isToday ? "text-amber-200" : "text-white/35")}>{DAYS[index]}</p>
                        <p className="mt-0.5 font-mono text-[11px] font-semibold tabular-nums text-white/75">{day.getUTCDate()}</p>
                      </div>
                    );
                  })}
                  {slots.map((slot) => (
                    <div key={slot} className="contents">
                      <div className="flex items-start justify-end pr-1 pt-2 font-mono text-[9px] text-white/30 tabular-nums">{slot}</div>
                      {days.map((day) => {
                        const key = `${dayKeyUTC(day)}|${slot}`;
                        const entry = entries.get(key);
                        const [hh, mm] = slot.split(":").map((n) => Number(n));
                        const slotDate = new Date(Date.UTC(day.getUTCFullYear(), day.getUTCMonth(), day.getUTCDate(), hh, mm, 0, 0));
                        const past = slotDate.getTime() < now.getTime();
                        return (
                          <div key={key} className={cn("min-h-[52px] rounded-xl border p-1.5", entry ? KIND_STYLE[entry.kind] : "border-white/[0.05] bg-white/[0.012]")}>
                            {entry ? (
                              <button type="button" onClick={onOpenDrafts} className="text-left">
                                <p className="text-[9px] font-medium leading-snug">{shortTitle(entry.draft.title)}</p>
                                <p className="mt-0.5 font-mono text-[8px] opacity-65">{KIND_LABEL[entry.kind]}</p>
                              </button>
                            ) : (
                              <span className="font-mono text-[9px] text-white/12">{past ? "·" : ""}</span>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </div>
        ) : null}
      </section>

      {/* Autopilot gate + cron / uptime commands */}
      <section className="glass rounded-[26px] p-5 sm:p-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <p className="font-mono text-[10px] uppercase tracking-[0.22em] text-kodak/80">Autopilot &amp; Cron</p>
            <h2 className="mt-2 text-[20px] font-semibold tracking-tight text-white">
              Publish <span className="font-serif-edit font-normal italic text-amber-100/90">Controls</span>
            </h2>
          </div>
          <div className="flex items-center gap-3 rounded-full border border-white/[0.09] bg-white/[0.035] px-3.5 py-2">
            <span className="text-[11px] font-medium text-white/70">Auto-Publish</span>
            <TactileToggle
              checked={settings.v2_auto_publish}
              onChange={(v) => onToggleAutoPublish?.(v)}
              disabled={autoPublishBusy || !onToggleAutoPublish}
              label="Auto-publish"
            />
          </div>
        </div>

        <div className="mt-4 grid grid-cols-2 gap-3">
          <div className="glass-soft rounded-xl p-3.5">
            <p className="font-mono text-[9px] uppercase tracking-[0.15em] text-white/35">Daily Quota</p>
            <p className="mt-1 text-[20px] font-semibold text-white tabular-nums">{settings.daily_limit}<span className="ml-1 text-[11px] font-normal text-white/35">/ day</span></p>
          </div>
          <div className="glass-soft rounded-xl p-3.5">
            <p className="font-mono text-[9px] uppercase tracking-[0.15em] text-white/35">Mode</p>
            <p className="mt-1 text-[20px] font-semibold text-white">{settings.v2_auto_publish ? "Live" : "Review"}</p>
          </div>
        </div>

        <div className="mt-5 space-y-4 rounded-[20px] border border-white/[0.08] bg-black/25 p-4">
          <div className="flex items-center gap-2">
            <Radio className="h-3.5 w-3.5 text-kodak" />
            <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-white/50">cron-job.org &amp; UptimeRobot</p>
          </div>
          <CopyRow label="Keep-awake · public health check" value={keepAwakeCmd} />
          <CopyRow label="Autopilot trigger · POST" value={autopilotCmd} />
          <p className="text-[11px] leading-relaxed text-white/40">
            Send <code className="font-mono text-white/65">Authorization: Bearer &lt;secret&gt;</code> only if an autopilot/API secret is configured in env. <code className="font-mono text-white/65">/health</code> stays public.
          </p>
        </div>

        <div className="mt-4 flex flex-wrap gap-2 text-[10px] text-white/35">
          <span className="inline-flex items-center gap-1.5 rounded-full border border-kodak/20 bg-kodak/[0.06] px-2.5 py-1 text-teal-200/80"><CheckCircle2 className="h-3 w-3" /> Public health</span>
          <span className="inline-flex items-center gap-1.5 rounded-full border border-solar/20 bg-solar/[0.07] px-2.5 py-1 text-amber-200/80"><Rocket className="h-3 w-3" /> Manual review gate intact</span>
        </div>
      </section>
    </div>
  );
}
