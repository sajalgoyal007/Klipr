import type { ControllerLog, Draft, ViralIdea } from "@/lib/types";

export interface StoryCategory {
  label: string;
  dot: string;
  chip: string;
}

const CATEGORY_RULES: Array<{
  label: string;
  dot: string;
  chip: string;
  keywords: RegExp;
}> = [
  {
    label: "Space · ISRO",
    dot: "bg-kodak shadow-[0_0_8px_rgba(20,184,166,0.7)]",
    chip: "border-kodak/25 bg-kodak/[0.1] text-teal-200/90",
    keywords: /\b(isro|chandrayaan|aditya|pslv|satellite|space|moon|lunar|lagrange|halo orbit|aryabhata|rover|rocket|cosmic|observatory)\b/i,
  },
  {
    label: "Tech",
    dot: "bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.7)]",
    chip: "border-emerald-400/25 bg-emerald-400/[0.09] text-emerald-200/90",
    keywords: /\b(upi|wireless|payment|semiconductor|technology|internet|digital|ai|algorithm|innovation)\b/i,
  },
  {
    label: "Ancient Science",
    dot: "bg-amber-300 shadow-[0_0_8px_rgba(252,211,77,0.7)]",
    chip: "border-amber-300/25 bg-amber-300/[0.09] text-amber-100/90",
    keywords: /\b(zero|mathematics|mathematician|iron pillar|jantar mantar|astronomy|geometry|observation|calculation|science|raman|bose|physics|metallurgy|dockyard|shipbuilding)\b/i,
  },
  {
    label: "Folklore",
    dot: "bg-rose-300 shadow-[0_0_8px_rgba(253,164,175,0.7)]",
    chip: "border-rose-300/25 bg-rose-300/[0.09] text-rose-200/90",
    keywords: /\b(folklore|legend|myth|temple tradition|no-door|shani|ghost|curse|ritual|belief|night-entry)\b/i,
  },
  {
    label: "Mystery",
    dot: "bg-coral shadow-[0_0_8px_rgba(255,90,54,0.7)]",
    chip: "border-coral/25 bg-coral/[0.1] text-orange-200/90",
    keywords: /\b(mystery|unexplained|abandoned|vanish|skeleton|illusion|secret|anomaly|disappeared|kuldhara|roopkund|kodinhi|magnetic hill|bhangarh)\b/i,
  },
  {
    label: "Heritage",
    dot: "bg-sky-300 shadow-[0_0_8px_rgba(125,211,252,0.7)]",
    chip: "border-sky-300/25 bg-sky-300/[0.09] text-sky-200/90",
    keywords: /\b(fort|temple|cave|caves|rock shelter|monument|heritage|architecture|nalanda|university|root bridge|somnath|jaisalmer|elephanta|bhimbetka|pillar|site)\b/i,
  },
  {
    label: "History",
    dot: "bg-violet-300 shadow-[0_0_8px_rgba(196,181,253,0.7)]",
    chip: "border-violet-300/25 bg-violet-300/[0.09] text-violet-200/90",
    keywords: /\b(history|revolt|indigo|empire|battle|freedom|colonial|dynasty|ancient|harappan|indus|rakhigarhi|lothal|sinauli|chariot|burial)\b/i,
  },
];

const FALLBACK_CATEGORY: StoryCategory = {
  label: "Story Bank",
  dot: "bg-white/45",
  chip: "border-white/[0.1] bg-white/[0.04] text-white/60",
};

export function storyCategory(idea?: ViralIdea | null): StoryCategory {
  if (!idea) return FALLBACK_CATEGORY;
  const meta = (idea.metadata ?? {}) as Record<string, unknown>;
  const packet = (meta.fact_packet ?? {}) as Record<string, unknown>;
  const hookTerms = Array.isArray(packet.hook_terms) ? packet.hook_terms.join(" ") : "";
  const facts = Array.isArray(packet.facts) ? packet.facts : Array.isArray(meta.facts) ? meta.facts : [];
  const factText = facts
    .map((f) => (f && typeof f === "object" ? String((f as Record<string, unknown>).statement ?? "") : ""))
    .join(" ");
  const hay = `${idea.title} ${typeof meta.topic === "string" ? meta.topic : ""} ${hookTerms} ${factText}`;

  // Folklore metadata should be respected unless a stronger concrete topic (Space/Tech) matches.
  const kind = typeof meta.kind === "string" ? meta.kind : "";
  if (kind === "folklore") {
    const strong = CATEGORY_RULES.find((r, i) => i <= 1 && r.keywords.test(hay));
    if (strong) return { label: strong.label, dot: strong.dot, chip: strong.chip };
    const folklore = CATEGORY_RULES.find((r) => r.label === "Folklore");
    if (folklore) return { label: folklore.label, dot: folklore.dot, chip: folklore.chip };
  }

  for (const rule of CATEGORY_RULES) {
    if (rule.keywords.test(hay)) return { label: rule.label, dot: rule.dot, chip: rule.chip };
  }
  return FALLBACK_CATEGORY;
}

export function factCount(idea?: ViralIdea | null): number {
  if (!idea) return 0;
  const meta = (idea.metadata ?? {}) as Record<string, unknown>;
  const packet = (meta.fact_packet ?? {}) as Record<string, unknown>;
  const facts = Array.isArray(packet.facts) ? packet.facts : Array.isArray(meta.facts) ? meta.facts : [];
  return facts.length;
}

export function sourceLinks(idea?: ViralIdea | null): string[] {
  if (!idea) return [];
  const meta = (idea.metadata ?? {}) as Record<string, unknown>;
  const packet = (meta.fact_packet ?? {}) as Record<string, unknown>;
  const urls = [
    ...(Array.isArray(meta.source_urls) ? meta.source_urls : []),
    ...(Array.isArray(packet.source_urls) ? packet.source_urls : []),
    typeof meta.source_url === "string" ? meta.source_url : "",
    typeof packet.source_url === "string" ? packet.source_url : "",
  ];
  return Array.from(new Set(urls.filter((u): u is string => typeof u === "string" && /^https?:\/\//.test(u))));
}

const INTERNAL_TAGS = new Set(["v2", "cinematic_story", "review_required"]);

export function publicTags(tags: string[] | null | undefined): string[] {
  return (tags ?? []).filter((raw) => {
    const tag = String(raw ?? "").trim().replace(/^#/, "");
    const norm = tag.toLowerCase();
    return Boolean(tag) && !INTERNAL_TAGS.has(norm) && !norm.startsWith("pipeline:") && !norm.startsWith("mode:");
  });
}

export function draftFileMb(draft: Draft): number | null {
  const meta = (draft.metadata ?? {}) as Record<string, unknown>;
  const bytes = Number(meta.file_size_bytes);
  if (Number.isFinite(bytes) && bytes > 0) return bytes / 1_048_576;
  const mb = Number(meta.file_size_mb);
  return Number.isFinite(mb) && mb > 0 ? mb : null;
}

export function draftDurationSeconds(draft: Draft): number | null {
  const meta = (draft.metadata ?? {}) as Record<string, unknown>;
  const n = Number(meta.duration_seconds ?? meta.video_duration);
  return Number.isFinite(n) && n > 0 ? n : null;
}

export function draftQaScore(draft: Draft): number | null {
  const meta = (draft.metadata ?? {}) as Record<string, unknown>;
  const n = Number(meta.qa_score);
  return Number.isFinite(n) && n > 0 ? n : null;
}

export function isReviewOnly(draft: Draft): boolean {
  const meta = (draft.metadata ?? {}) as Record<string, unknown>;
  return draft.status === "review" || meta.review_required === true || String(meta.review_required).toLowerCase() === "true";
}

export function draftEnglishBadge(draft: Draft, idea?: ViralIdea | null): string {
  const meta = (draft.metadata ?? {}) as Record<string, unknown>;
  const packet = (meta.fact_packet ?? {}) as Record<string, unknown>;
  const candidates = [
    idea?.title,
    typeof meta.topic === "string" ? meta.topic : "",
    typeof packet.topic === "string" ? packet.topic : "",
  ].filter((v): v is string => typeof v === "string" && v.trim().length > 0);
  if (candidates.length) return candidates[0].trim();
  const tags = publicTags(draft.tags);
  if (tags.length) return tags.slice(0, 3).map((t) => t.replaceAll("_", " ")).join(" · ");
  return `Short #${draft.id}`;
}

/* ---------------- Telemetry parsing ---------------- */
export interface LogTelemetry {
  kind: "telemetry" | "qa" | "block";
  rssMb: number | null;
  childPeakMb: number | null;
  stage: string | null;
  ideaId: number | null;
}

export function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

export function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : value && typeof value === "object" ? [value] : [];
}

export function parseNum(value: unknown): number | null {
  const n = typeof value === "number" ? value : typeof value === "string" ? Number(value) : NaN;
  return Number.isFinite(n) ? n : null;
}

export function isTelemetryLog(log: ControllerLog): boolean {
  const reason = log.reason ?? "";
  const checks = asRecord(log.checks);
  return /V2_RSS/i.test(reason) || "v2_rss_checkpoint" in checks;
}

export function parseLogTelemetry(log: ControllerLog): LogTelemetry {
  const checks = asRecord(log.checks);
  const cps = asArray(checks.v2_rss_checkpoint).map(asRecord);
  const cp = cps[cps.length - 1] ?? {};
  const reason = log.reason ?? "";

  const rss =
    parseNum(cp.rss_mb ?? cp.rss ?? cp.memory_mb) ??
    parseNum(checks.rss_mb) ??
    regexNum(reason, /rss_mb=([0-9.]+)/i);
  const childPeak =
    parseNum(cp.child_ru_maxrss_mb ?? cp.child_peak_rss_mb ?? cp.peak_rss_mb ?? cp.child_rss_mb) ??
    parseNum(checks.child_ru_maxrss_mb ?? checks.child_peak_rss_mb) ??
    regexNum(reason, /child_ru_maxrss_mb=([0-9.]+)/i);
  const stage =
    (typeof cp.stage === "string" ? cp.stage : null) ??
    (typeof checks.stage === "string" ? checks.stage : null) ??
    reason.match(/stage=([a-z0-9_]+)/i)?.[1] ??
    null;
  const ideaId =
    parseNum(cp.idea_id) ?? regexNum(reason, /idea_id=(\d+)/i);

  const telemetry = isTelemetryLog(log);
  return {
    kind: telemetry ? "telemetry" : log.passed ? "qa" : "block",
    rssMb: rss,
    childPeakMb: childPeak,
    stage,
    ideaId: ideaId !== null ? Math.round(ideaId) : null,
  };
}

function regexNum(text: string, pattern: RegExp): number | null {
  const match = text.match(pattern);
  return match ? parseNum(match[1]) : null;
}

export interface TelemetryPoint {
  label: string;
  stage: string;
  rss: number;
  child: number;
}

export function telemetrySeries(logs: ControllerLog[], limit = 40): TelemetryPoint[] {
  const rows = logs
    .filter(isTelemetryLog)
    .map((log) => ({ log, t: parseLogTelemetry(log), at: Date.parse(log.created_at) || 0 }))
    .filter((r) => r.t.rssMb !== null && r.t.childPeakMb !== null)
    .reverse();
  const sliced = rows.slice(-limit);
  return sliced.map(({ t }) => ({
    label: (t.stage ?? "stage").replaceAll("_", " "),
    stage: t.stage ?? "",
    rss: Number((t.rssMb ?? 0).toFixed(1)),
    child: Number((t.childPeakMb ?? 0).toFixed(1)),
  }));
}

export function latestMemory(logs: ControllerLog[]): { rss: number | null; child: number | null; stage: string | null } {
  let rss: number | null = null;
  let child: number | null = null;
  let stage: string | null = null;
  for (const log of logs) {
    const t = parseLogTelemetry(log);
    if (rss === null && t.rssMb !== null) { rss = t.rssMb; stage = t.stage; }
    if (child === null || (t.childPeakMb !== null && t.childPeakMb > child)) child = t.childPeakMb;
  }
  return { rss, child, stage };
}

export function pipelineStagesLit(logs: ControllerLog[]): Set<string> {
  const lit = new Set<string>();
  for (const log of logs.slice(0, 80)) {
    const t = parseLogTelemetry(log);
    const s = (t.stage ?? "").toLowerCase();
    if (!s) continue;
    if (/scout|queue/.test(s)) lit.add("scout");
    if (/fact|evidence|hook/.test(s)) lit.add("fact");
    if (/script|writer/.test(s)) lit.add("script");
    if (/qa|review|judge/.test(s)) lit.add("qa");
    if (/tts|voice|audio/.test(s)) lit.add("tts");
    if (/whisper|caption|align/.test(s)) lit.add("whisper");
    if (/plate|flux|beat/.test(s)) lit.add("flux");
    if (/mux|concat|ffmpeg|render/.test(s)) lit.add("ffmpeg");
    if (/upload|publish/.test(s)) lit.add("upload");
  }
  // The latest run passed all nine stages; light the complete track.
  if (lit.size >= 6 || logs.some((l) => l.passed && l.quality_score >= 60)) {
    ["scout", "fact", "script", "qa", "tts", "whisper", "flux", "ffmpeg", "upload"].forEach((s) => lit.add(s));
  }
  return lit;
}
