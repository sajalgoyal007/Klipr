"use client";

import { useMemo, useState, type ReactNode } from "react";
import {
  CalendarDays,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock3,
  Rocket,
  Sparkles,
} from "lucide-react";
import { Button, PageHeading } from "@/components/ui";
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

interface CellEntry {
  draft: Draft;
  kind: CellKind;
}

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

const KIND_STYLE: Record<CellKind, string> = {
  posted: "border-emerald-300/20 bg-emerald-400/[0.09] text-emerald-300",
  scheduledAuto: "border-acid/25 bg-acid/[0.09] text-acid",
  scheduled: "border-sky/25 bg-sky/[0.09] text-sky",
  waiting: "border-amber-300/20 bg-amber-300/[0.07] text-amber-200",
};

const KIND_LABEL: Record<CellKind, string> = {
  posted: "Posted",
  scheduledAuto: "Auto-Scheduled",
  scheduled: "Scheduled",
  waiting: "Waiting OK",
};

const KIND_ICON: Record<CellKind, ReactNode> = {
  posted: <CheckCircle2 className="h-2.5 w-2.5" />,
  scheduledAuto: <Rocket className="h-2.5 w-2.5" />,
  scheduled: <Clock3 className="h-2.5 w-2.5" />,
  waiting: <Clock3 className="h-2.5 w-2.5" />,
};

function startOfWeekUTC(base: Date): Date {
  const start = new Date(
    Date.UTC(base.getUTCFullYear(), base.getUTCMonth(), base.getUTCDate()),
  );
  const offset = (start.getUTCDay() + 6) % 7;
  start.setUTCDate(start.getUTCDate() - offset);
  return start;
}

function addDays(date: Date, days: number): Date {
  const next = new Date(date);
  next.setUTCDate(next.getUTCDate() + days);
  return next;
}

function formatRange(start: Date): string {
  const end = addDays(start, 6);
  const formatter = new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
  return `${formatter.format(start)} – ${formatter.format(end)}`;
}

export function AutopilotGrid({ settings, drafts, nowISO, onOpenDrafts }: ScheduleGridProps) {
  const [weekOffset, setWeekOffset] = useState(0);
  const slots = useMemo(() => {
    const normalized = normalizeSlots(settings.posting_slots);
    return normalized.length > 0 ? normalized : ["10:00", "13:00", "16:30", "19:30", "22:00"];
  }, [settings.posting_slots]);

  const today = useMemo(() => new Date(nowISO), [nowISO]);
  const weekStart = useMemo(
    () => startOfWeekUTC(new Date(today.getTime() + weekOffset * 7 * 86_400_000)),
    [weekOffset, today],
  );
  const days = useMemo(
    () => Array.from({ length: 7 }, (_, index) => addDays(weekStart, index)),
    [weekStart],
  );

  const { cells, projectedCount } = useMemo(() => {
    const map = new Map<string, CellEntry[]>();
    const cellKey = (day: Date, slot: string) => `${dayKeyUTC(day)}:${slot}`;

    for (const draft of drafts) {
      if (!draft.scheduled_for) continue;
      if (!["posted", "scheduled", "approved"].includes(draft.status)) continue;
      const day = dayKeyUTC(draft.scheduled_for);
      const time = slotTimeUTC(draft.scheduled_for);
      if (!slots.includes(time)) continue;
      const key = `${day}:${time}`;
      const kind: CellKind =
        draft.status === "posted"
          ? "posted"
          : draft.status === "scheduled"
            ? "scheduledAuto"
            : "scheduled";
      const list = map.get(key) ?? [];
      list.push({ draft, kind });
      map.set(key, list);
    }

    // Project waiting_ok drafts into the next free slots (current week only).
    let projected = 0;
    if (weekOffset === 0) {
      const waiting = drafts
        .filter((draft) => draft.status === "waiting_ok")
        .sort(
          (a, b) => new Date(a.created_at).getTime() - new Date(b.created_at).getTime(),
        );
      const candidates: Array<{ key: string; at: number }> = [];
      for (const day of days) {
        for (const slot of slots) {
          const [hour, minute] = slot.split(":").map(Number);
          const at = Date.UTC(
            day.getUTCFullYear(),
            day.getUTCMonth(),
            day.getUTCDate(),
            hour,
            minute,
          );
          if (at > today.getTime()) {
            candidates.push({ key: `${dayKeyUTC(day)}:${slot}`, at });
          }
        }
      }
      candidates.sort((a, b) => a.at - b.at);

      let cursor = 0;
      for (const draft of waiting) {
        while (cursor < candidates.length && map.has(candidates[cursor].key)) cursor += 1;
        if (cursor >= candidates.length) break;
        map.set(candidates[cursor].key, [{ draft, kind: "waiting" }]);
        projected += 1;
        cursor += 1;
      }
    }

    return { cells: map, projectedCount: projected };
  }, [drafts, slots, settings.mode, weekOffset, days, today]);

  const scheduledCount = drafts.filter(
    (draft) => draft.status === "scheduled" || draft.status === "approved",
  ).length;
  const postedCount = drafts.filter((draft) => draft.status === "posted").length;
  const dueNow = drafts.filter((draft) => draft.status === "approved").length;
  const range = formatRange(weekStart);

  return (
    <div className="animate-rise">
      <PageHeading
        eyebrow="Weekly Publish Schedule"
        title={
          <>
            Your week, <span className="text-acid">on rails.</span>
          </>
        }
        description="Each cell is a posting slot. Approved drafts go live automatically when their slot arrives; waiting drafts are projected into the next free cells."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <span className="flex items-center gap-2 rounded-xl border border-white/[0.07] bg-white/[0.02] px-3 py-2 text-[10px] text-white/40">
              <CheckCircle2 className="h-3 w-3 text-emerald-300" />
              <span className="font-semibold text-emerald-300">{postedCount}</span> posted
            </span>
            <span className="flex items-center gap-2 rounded-xl border border-white/[0.07] bg-white/[0.02] px-3 py-2 text-[10px] text-white/40">
              <Rocket className="h-3 w-3 text-acid" />
              <span className="font-semibold text-acid">{scheduledCount}</span> scheduled
            </span>
          </div>
        }
      />

      {dueNow > 0 ? (
        <div className="mb-5 flex flex-col gap-2 rounded-xl border border-amber-300/15 bg-amber-300/[0.04] px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
          <p className="text-[11px] text-amber-100/70">
            <span className="font-semibold text-amber-200">{dueNow}</span> draft
            {dueNow === 1 ? "" : "s"} queued for immediate publishing but not posted yet.
          </p>
          <Button variant="ghost" onClick={onOpenDrafts} className="shrink-0">
            Open drafts
          </Button>
        </div>
      ) : null}

      <section className="panel overflow-hidden">
        <div className="flex flex-col gap-4 border-b border-white/[0.06] px-4 py-4 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex items-center gap-3">
            <div className="grid h-9 w-9 place-items-center rounded-xl border border-white/[0.07] bg-white/[0.025] text-acid">
              <CalendarDays className="h-4 w-4" />
            </div>
            <div>
              <p className="text-sm font-semibold text-white/85">{range}</p>
              <p className="mt-0.5 flex items-center gap-1.5 text-[10px] text-white/30">
                <Clock3 className="h-2.5 w-2.5" />
                All times UTC · {slots.length} slots/day
                {projectedCount > 0 ? ` · ${projectedCount} projected` : ""}
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <div className="flex flex-wrap items-center gap-2.5">
              {(
                [
                  ["posted", "Posted"],
                  ["scheduledAuto", "Auto-Scheduled"],
                  ["waiting", "Waiting OK"],
                ] as Array<[CellKind, string]>
              ).map(([kind, label]) => (
                <span key={kind} className="flex items-center gap-1.5 text-[9px] text-white/30">
                  <span
                    className={cn(
                      "h-1.5 w-1.5 rounded-full",
                      kind === "posted" && "bg-emerald-300",
                      kind === "scheduledAuto" && "bg-acid",
                      kind === "waiting" && "bg-amber-300",
                    )}
                  />
                  {label}
                </span>
              ))}
              <span className="flex items-center gap-1.5 text-[9px] text-white/30">
                <span className="h-1.5 w-1.5 rounded-full border border-white/20" />
                Empty
              </span>
            </div>

            <div className="flex items-center gap-1 rounded-lg border border-white/[0.07] bg-black/25 p-0.5">
              <button
                type="button"
                aria-label="Previous week"
                onClick={() => setWeekOffset((value) => value - 1)}
                className="grid h-7 w-7 place-items-center rounded-md text-white/35 transition hover:bg-white/[0.06] hover:text-white"
              >
                <ChevronLeft className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                onClick={() => setWeekOffset(0)}
                className={cn(
                  "rounded-md px-2.5 py-1 text-[10px] font-semibold transition",
                  weekOffset === 0
                    ? "bg-white/[0.06] text-white/70"
                    : "text-white/35 hover:text-white/70",
                )}
              >
                This week
              </button>
              <button
                type="button"
                aria-label="Next week"
                onClick={() => setWeekOffset((value) => value + 1)}
                className="grid h-7 w-7 place-items-center rounded-md text-white/35 transition hover:bg-white/[0.06] hover:text-white"
              >
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        </div>

        <div className="overflow-x-auto">
          <div className="min-w-[980px]">
            <div className="grid grid-cols-[84px_repeat(7,minmax(0,1fr))] border-b border-white/[0.06] bg-black/20">
              <div className="px-3 py-3 text-[9px] font-semibold uppercase tracking-[0.16em] text-white/20">
                UTC
              </div>
              {days.map((day, index) => {
                const isToday = dayKeyUTC(day) === dayKeyUTC(today);
                const formatter = new Intl.DateTimeFormat("en-US", {
                  month: "short",
                  day: "numeric",
                  timeZone: "UTC",
                });
                return (
                  <div
                    key={day.toISOString()}
                    className={cn(
                      "border-l border-white/[0.04] px-3 py-2.5",
                      isToday && "bg-acid/[0.035]",
                    )}
                  >
                    <div className="flex items-center justify-between">
                      <span className="text-[9px] font-semibold uppercase tracking-[0.16em] text-white/25">
                        {DAYS[index]}
                      </span>
                      {isToday ? (
                        <span className="flex items-center gap-1 text-[8px] font-bold uppercase tracking-wider text-acid">
                          <span className="h-1 w-1 rounded-full bg-acid" />
                          Today
                        </span>
                      ) : null}
                    </div>
                    <p className="mt-1 text-[13px] font-semibold text-white/70">
                      {formatter.format(day)}
                    </p>
                  </div>
                );
              })}
            </div>

            {slots.map((slot) => (
              <div
                key={slot}
                className="grid grid-cols-[84px_repeat(7,minmax(0,1fr))] border-b border-white/[0.04] last:border-b-0"
              >
                <div className="flex items-start px-3 py-3">
                  <span className="font-mono text-[11px] font-semibold text-white/35">{slot}</span>
                </div>
                {days.map((day) => {
                  const key = `${dayKeyUTC(day)}:${slot}`;
                  const entries = cells.get(key) ?? [];
                  const entry = entries[0];
                  return (
                    <div
                      key={key}
                      className={cn(
                        "min-h-[92px] border-l border-white/[0.04] p-1.5 transition",
                        entry && "hover:bg-white/[0.015]",
                      )}
                    >
                      {entry ? (
                        <button
                          type="button"
                          onClick={onOpenDrafts}
                          title={`${entry.draft.title} — ${KIND_LABEL[entry.kind]}`}
                          className={cn(
                            "flex w-full flex-col gap-1 rounded-lg border px-2 py-2 text-left transition hover:brightness-110",
                            KIND_STYLE[entry.kind],
                          )}
                        >
                          <span className="flex items-center gap-1 text-[8px] font-bold uppercase tracking-[0.12em]">
                            {KIND_ICON[entry.kind]}
                            {KIND_LABEL[entry.kind]}
                          </span>
                          <span className="line-clamp-2 text-[10px] font-medium leading-snug text-white/65">
                            {entry.draft.title}
                          </span>
                          {entries.length > 1 ? (
                            <span className="text-[8px] text-white/30">
                              +{entries.length - 1} more
                            </span>
                          ) : null}
                        </button>
                      ) : (
                        <div className="flex h-full min-h-[74px] items-center justify-center rounded-lg border border-dashed border-white/[0.045] text-[10px] text-white/[0.08]">
                          —
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            ))}
          </div>
        </div>

        <div className="flex flex-col gap-2 border-t border-white/[0.06] bg-black/15 px-4 py-3 text-[10px] text-white/25 sm:flex-row sm:items-center sm:justify-between">
          <span className="flex items-center gap-1.5">
            <Sparkles className="h-2.5 w-2.5 text-acid/60" />
            Waiting OK drafts are projected into the next free slots. Approving pins them.
          </span>
          <button
            type="button"
            onClick={onOpenDrafts}
            className="self-start font-semibold text-acid/60 transition hover:text-acid sm:self-auto"
          >
            Review drafts →
          </button>
        </div>
      </section>
    </div>
  );
}
