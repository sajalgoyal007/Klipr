"use client";

import { useMemo, useState } from "react";
import { CalendarDays, CheckCircle2, ChevronLeft, ChevronRight, Clock3, Rocket } from "lucide-react";
import { cn } from "@/lib/utils";
import { dayKeyUTC, normalizeSlots, slotTimeUTC } from "@/lib/schedule";
import type { Draft, PublicSettings } from "@/lib/types";

interface ScheduleGridProps {
  settings: PublicSettings;
  drafts: Draft[];
  nowISO: string;
  onOpenDrafts: () => void;
}

type CellKind = "posted" | "scheduledAuto" | "scheduled" | "waiting";

interface CellEntry { draft: Draft; kind: CellKind; }

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const KIND_STYLE: Record<CellKind, string> = {
  posted: "border-emerald-300/20 bg-emerald-400/[0.08] text-emerald-200/85",
  scheduledAuto: "border-[#FF6B2C]/20 bg-[#FF6B2C]/[0.08] text-[#FFB08A]",
  scheduled: "border-sky-300/20 bg-sky-400/[0.08] text-sky-200/85",
  waiting: "border-amber-300/20 bg-amber-300/[0.07] text-amber-200/85",
};
const KIND_LABEL: Record<CellKind, string> = { posted: "Posted", scheduledAuto: "Auto-scheduled", scheduled: "Scheduled", waiting: "Waiting OK" };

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
  const day = new Intl.DateTimeFormat("en-US", { day: "numeric", timeZone: "UTC" });
  if (sameMonth) return `${month.format(start)} ${start.getUTCDate()}–${end.getUTCDate()}`;
  return `${monthDay.format(start)} – ${monthDay.format(end)}`;
}

function shortTitle(title: string): string {
  const clean = title.replace(/^#+\s*/, "").trim();
  return clean.length > 34 ? `${clean.slice(0, 33).trimEnd()}…` : clean;
}

function kindForDraft(draft: Draft, autoPublish: boolean): CellKind | null {
  if (draft.status === "posted") return "posted";
  if (draft.status === "scheduled") return autoPublish ? "scheduledAuto" : "scheduled";
  if (draft.status === "approved") return "scheduled";
  if (draft.status === "waiting_ok") return "waiting";
  return null;
}

export function AutopilotGrid({ settings, drafts, nowISO, onOpenDrafts }: ScheduleGridProps) {
  const now = useMemo(() => new Date(nowISO), [nowISO]);
  const [weekOffset, setWeekOffset] = useState(0);
  const slots = useMemo(() => normalizeSlots(settings.posting_slots), [settings.posting_slots]);
  const weekStart = useMemo(() => addDaysUTC(startOfWeekUTC(now), weekOffset * 7), [now, weekOffset]);
  const days = useMemo(() => Array.from({ length: 7 }, (_, i) => addDaysUTC(weekStart, i)), [weekStart]);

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

  return (
    <div className="overflow-hidden rounded-2xl border border-white/[0.07] bg-[#111114] p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-[14px] font-semibold text-white">Schedule</p>
          <p className="mt-1 text-[12px] leading-relaxed text-white/42">Posting slots and scheduled drafts (UTC).</p>
        </div>
        <div className="flex items-center gap-2">
          <button type="button" onClick={() => setWeekOffset((v) => v - 1)} className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-white/[0.07] bg-white/[0.02] text-white/60 hover:text-white"><ChevronLeft className="h-4 w-4" /></button>
          <div className="min-w-[150px] text-center text-[12px] font-medium text-white/70 tabular-nums">{formatWeekRange(weekStart)}</div>
          <button type="button" onClick={() => setWeekOffset((v) => v + 1)} className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-white/[0.07] bg-white/[0.02] text-white/60 hover:text-white"><ChevronRight className="h-4 w-4" /></button>
        </div>
      </div>

      <div className="mt-4 flex flex-wrap gap-2 text-[10px]">
        {(["posted", "scheduledAuto", "scheduled", "waiting"] as CellKind[]).map((kind) => (
          <span key={kind} className={cn("inline-flex items-center gap-1.5 rounded-full border px-2 py-1", KIND_STYLE[kind])}>
            {kind === "posted" ? <CheckCircle2 className="h-3 w-3" /> : kind === "scheduledAuto" ? <Rocket className="h-3 w-3" /> : <Clock3 className="h-3 w-3" />}
            {KIND_LABEL[kind]}
          </span>
        ))}
      </div>

      <div className="mt-4 overflow-x-auto">
        <div className="min-w-[760px]">
          <div className="grid grid-cols-[72px_repeat(7,minmax(0,1fr))] gap-2">
            <div />
            {days.map((day, index) => {
              const key = dayKeyUTC(day);
              const isToday = key === todayKey;
              return (
                <div key={key} className={cn("rounded-lg border px-2 py-2 text-center", isToday ? "border-[#FF6B2C]/25 bg-[#FF6B2C]/[0.05]" : "border-white/[0.06] bg-white/[0.015]")}>
                  <p className={cn("text-[10px] font-medium", isToday ? "text-[#FFB08A]" : "text-white/40")}>{DAYS[index]}</p>
                  <p className={cn("mt-0.5 text-[12px] font-semibold tabular-nums", isToday ? "text-white" : "text-white/65")}>{day.getUTCDate()}</p>
                </div>
              );
            })}

            {slots.map((slot) => (
              <div key={slot} className="contents">
                <div className="flex items-start justify-end pr-1 pt-2 text-[10px] text-white/30 tabular-nums">{slot}</div>
                {days.map((day) => {
                  const key = `${dayKeyUTC(day)}|${slot}`;
                  const entry = entries.get(key);
                  const [hh, mm] = slot.split(':').map((n) => Number(n));
                      const slotDate = new Date(Date.UTC(day.getUTCFullYear(), day.getUTCMonth(), day.getUTCDate(), hh, mm, 0, 0));
                  const past = slotDate.getTime() < now.getTime();
                  return (
                    <div key={key} className={cn("min-h-[64px] rounded-lg border p-2", entry ? KIND_STYLE[entry.kind] : past ? "border-white/[0.04] bg-white/[0.01]" : "border-white/[0.06] bg-white/[0.015]")}> 
                      {entry ? (
                        <button type="button" onClick={onOpenDrafts} className="text-left">
                          <p className="text-[10px] font-medium leading-snug">{shortTitle(entry.draft.title)}</p>
                          <p className="mt-1 text-[9px] opacity-70">{KIND_LABEL[entry.kind]}</p>
                        </button>
                      ) : (
                        <span className="text-[9px] text-white/15">{past ? "—" : "Open"}</span>
                      )}
                    </div>
                  );
                })}
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="mt-4 flex items-center gap-2 text-[11px] text-white/35">
        <CalendarDays className="h-3.5 w-3.5" />
        <span>Slots: {slots.join(", ")} UTC</span>
      </div>
    </div>
  );
}
