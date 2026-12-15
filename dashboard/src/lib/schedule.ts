/** Scheduling helpers. All posting slots are interpreted and stored in UTC. */

export function parseSlot(slot: string): [number, number] | null {
  const match = /^([01]?\d|2[0-3]):([0-5]\d)$/.exec(slot.trim());
  if (!match) return null;
  return [Number(match[1]), Number(match[2])];
}

export function normalizeSlots(slots: unknown): string[] {
  if (!Array.isArray(slots)) return [];
  const cleaned = slots
    .map((slot) => (typeof slot === "string" ? slot.trim() : ""))
    .filter((slot) => parseSlot(slot) !== null)
    .map((slot) => {
      const [hour, minute] = parseSlot(slot)!;
      return `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
    });
  return Array.from(new Set(cleaned)).sort();
}

/** All candidate slot instants for the next `days` days, ascending. */
export function upcomingSlots(slots: string[], from = new Date(), days = 8): Date[] {
  const parsed = normalizeSlots(slots);
  const candidates: Date[] = [];
  for (let offset = 0; offset < days; offset += 1) {
    const day = new Date(
      Date.UTC(from.getUTCFullYear(), from.getUTCMonth(), from.getUTCDate() + offset),
    );
    for (const slot of parsed) {
      const [hour, minute] = parseSlot(slot)!;
      const candidate = new Date(
        Date.UTC(day.getUTCFullYear(), day.getUTCMonth(), day.getUTCDate(), hour, minute, 0, 0),
      );
      if (candidate.getTime() > from.getTime()) candidates.push(candidate);
    }
  }
  return candidates.sort((a, b) => a.getTime() - b.getTime());
}

export function nextFreeSlot(
  slots: string[],
  occupied: Array<string | null | undefined>,
  from = new Date(),
): Date {
  const taken = new Set(
    occupied
      .filter((value): value is string => Boolean(value))
      .map((value) => new Date(value).getTime())
      .filter((value) => !Number.isNaN(value)),
  );
  const candidates = upcomingSlots(slots, from, 14);
  for (const candidate of candidates) {
    if (!taken.has(candidate.getTime())) return candidate;
  }
  return candidates[0] ?? new Date(from.getTime() + 60 * 60 * 1000);
}

/** HH:MM in UTC — stable across server and client. */
export function slotTimeUTC(value: string | Date): string {
  const date = typeof value === "string" ? new Date(value) : value;
  return `${String(date.getUTCHours()).padStart(2, "0")}:${String(date.getUTCMinutes()).padStart(2, "0")}`;
}

/** YYYY-MM-DD in UTC. */
export function dayKeyUTC(value: string | Date): string {
  const date = typeof value === "string" ? new Date(value) : value;
  return date.toISOString().slice(0, 10);
}

export function formatSlotLabel(value: string | Date): string {
  const date = typeof value === "string" ? new Date(value) : value;
  return new Intl.DateTimeFormat("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "UTC",
    hour12: false,
  }).format(date);
}
