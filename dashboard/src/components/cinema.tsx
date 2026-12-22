"use client";

import {
  useEffect,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type CSSProperties,
  type MouseEvent,
  type ReactNode,
} from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Check, Copy, X } from "lucide-react";
import { cn } from "@/lib/utils";

/* ---------------- CountUp ---------------- */
export function CountUp({
  value,
  duration = 900,
  decimals = 0,
  className,
}: {
  value: number;
  duration?: number;
  decimals?: number;
  className?: string;
}) {
  const safe = Number.isFinite(value) ? value : 0;
  const [display, setDisplay] = useState(0);
  const previous = useRef(0);

  useEffect(() => {
    const from = previous.current;
    const delta = safe - from;
    if (Math.abs(delta) < 0.0001) return;
    const start = performance.now();
    let raf = 0;
    const tick = (now: number) => {
      const t = Math.min(1, (now - start) / duration);
      const eased = 1 - Math.pow(1 - t, 3);
      setDisplay(from + delta * eased);
      if (t < 1) raf = requestAnimationFrame(tick);
      else {
        previous.current = safe;
        setDisplay(safe);
      }
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [safe, duration]);

  return (
    <span className={cn("tabular-nums", className)}>
      {decimals > 0
        ? display.toLocaleString("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals })
        : Math.round(display).toLocaleString("en-US")}
    </span>
  );
}

/* ---------------- BlurText ---------------- */
export function BlurText({
  text,
  className,
  delay = 0,
}: {
  text: string;
  className?: string;
  delay?: number;
}) {
  return (
    <motion.span
      key={text}
      initial={{ opacity: 0, filter: "blur(10px)", y: 6 }}
      animate={{ opacity: 1, filter: "blur(0px)", y: 0 }}
      transition={{ duration: 0.55, delay, ease: [0.22, 1, 0.36, 1] }}
      className={cn("inline-block", className)}
    >
      {text}
    </motion.span>
  );
}

/* ---------------- Mouse-tracked glare / spotlight ---------------- */
function usePointerVars(ref: React.RefObject<HTMLElement | null>, a: string, b: string) {
  return (e: MouseEvent<HTMLElement>) => {
    const rect = (ref.current ?? e.currentTarget).getBoundingClientRect();
    e.currentTarget.style.setProperty(a, `${e.clientX - rect.left}px`);
    e.currentTarget.style.setProperty(b, `${e.clientY - rect.top}px`);
  };
}

export function GlareHover({
  children,
  className,
  style,
}: {
  children: ReactNode;
  className?: string;
  style?: CSSProperties;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const onMove = usePointerVars(ref, "--gx", "--gy");
  return (
    <div ref={ref} onMouseMove={onMove} className={cn("glare-host relative overflow-hidden", className)} style={style}>
      {children}
      <div className="glare-layer" />
    </div>
  );
}

export function SpotlightCard({
  children,
  className,
  style,
}: {
  children: ReactNode;
  className?: string;
  style?: CSSProperties;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const onMove = usePointerVars(ref, "--mx", "--my");
  return (
    <div ref={ref} onMouseMove={onMove} className={cn("spotlight-card glass", className)} style={style}>
      {children}
    </div>
  );
}

export function BorderBeam({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cn("relative overflow-hidden", className)}>
      <div className="border-beam-ring" />
      {children}
    </div>
  );
}

/* ---------------- Buttons ---------------- */
export function ShimmerButton({
  children,
  className,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button type="button" className={cn("shimmer-btn", className)} {...props}>
      <span className="relative z-10 inline-flex items-center gap-2">{children}</span>
    </button>
  );
}

export function GlassButton({
  children,
  className,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button type="button" className={cn("btn-glass", className)} {...props}>
      {children}
    </button>
  );
}

export function PrimaryGlassButton({
  children,
  className,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button type="button" className={cn("primary-glass", className)} {...props}>
      {children}
    </button>
  );
}

/* ---------------- Circular SVG ring ---------------- */
export function ProgressRing({
  value,
  max = 100,
  size = 64,
  stroke = 5,
  color = "#F59E0B",
  track = "rgba(255,255,255,0.09)",
  label,
  sublabel,
  className,
}: {
  value: number;
  max?: number;
  size?: number;
  stroke?: number;
  color?: string;
  track?: string;
  label?: ReactNode;
  sublabel?: string;
  className?: string;
}) {
  const radius = (size - stroke) / 2;
  const circumference = 2 * Math.PI * radius;
  const pct = Math.max(0, Math.min(1, max > 0 ? value / max : 0));
  return (
    <div className={cn("relative inline-grid place-items-center shrink-0", className)} style={{ width: size, height: size }}>
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={radius} fill="none" stroke={track} strokeWidth={stroke} />
        <motion.circle
          cx={size / 2}
          cy={size / 2}
          r={radius}
          fill="none"
          stroke={color}
          strokeWidth={stroke}
          strokeLinecap="round"
          strokeDasharray={circumference}
          initial={{ strokeDashoffset: circumference }}
          animate={{ strokeDashoffset: circumference * (1 - pct) }}
          transition={{ duration: 0.9, ease: [0.22, 1, 0.36, 1] }}
          style={{ filter: `drop-shadow(0 0 6px ${color}66)` }}
        />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center leading-none">
        <span className="font-semibold tracking-tight text-white tabular-nums" style={{ fontSize: size > 70 ? 22 : 16 }}>
          {label ?? Math.round(value)}
        </span>
        {sublabel ? <span className="mt-1 font-mono text-[9px] uppercase tracking-[0.14em] text-white/40">{sublabel}</span> : null}
      </div>
    </div>
  );
}

/* ---------------- Ambient mesh canvas + film grain ---------------- */
export function AmbientCanvas({
  a = "rgba(245, 158, 11, 0.16)",
  b = "rgba(255, 90, 54, 0.12)",
  c = "rgba(20, 184, 166, 0.10)",
  focus = "left",
}: {
  a?: string;
  b?: string;
  c?: string;
  focus?: "left" | "center" | "right";
}) {
  const x = focus === "left" ? "12%" : focus === "right" ? "74%" : "42%";
  return (
    <>
      <div aria-hidden className="pointer-events-none fixed inset-0 z-0 overflow-hidden">
        <div className="absolute inset-0" style={{ background: "radial-gradient(ellipse 80% 55% at 50% -10%, rgba(255,255,255,0.035), transparent 70%)" }} />
        <div
          className="ambient-orb"
          style={{ width: 660, height: 660, top: -240, left: x, background: a, transform: "translateX(-50%)" }}
        />
        <div
          className="ambient-orb"
          style={{ width: 520, height: 520, top: 120, right: -180, background: b }}
        />
        <div
          className="ambient-orb"
          style={{ width: 480, height: 480, bottom: -220, left: "20%", background: c }}
        />
        <div
          className="absolute inset-0"
          style={{ background: "linear-gradient(180deg, transparent 55%, #060608 100%)" }}
        />
      </div>
      <div aria-hidden className="film-grain" />
    </>
  );
}

/* ---------------- Copy helpers ---------------- */
export function CopyButton({ value, label = "Copy", className }: { value: string; label?: string; className?: string }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    } catch {
      /* clipboard unavailable */
    }
  }
  return (
    <GlassButton onClick={() => void copy()} className={cn("h-8 px-3 text-[11px]", className)} aria-label={label}>
      {copied ? <Check className="h-3.5 w-3.5 text-kodak" /> : <Copy className="h-3.5 w-3.5" />}
      <span>{copied ? "Copied" : label}</span>
    </GlassButton>
  );
}

export function CopyRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <p className="mb-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-white/38">{label}</p>
      <div className="flex min-w-0 items-stretch gap-2">
        <code className="min-w-0 flex-1 overflow-x-auto whitespace-nowrap rounded-xl border border-white/[0.08] bg-black/30 px-3 py-2 font-mono text-[11px] text-white/65 thin-scrollbar">
          {value || "—"}
        </code>
        <CopyButton value={value} label="" className="w-9 shrink-0 px-0" />
      </div>
    </div>
  );
}

/* ---------------- Glass drawer ---------------- */
export function GlassDrawer({
  open,
  title,
  eyebrow = "Screening Room",
  onClose,
  children,
  wide = false,
}: {
  open: boolean;
  title: string;
  eyebrow?: string;
  onClose: () => void;
  children: ReactNode;
  wide?: boolean;
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  return (
    <AnimatePresence>
      {open ? (
        <div className="fixed inset-0 z-[70]">
          <motion.button
            aria-label="Close drawer"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            className="absolute inset-0 bg-black/65 backdrop-blur-sm"
            onClick={onClose}
          />
          <motion.aside
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%" }}
            transition={{ type: "spring", stiffness: 360, damping: 38 }}
            className={cn("absolute inset-y-0 right-0 flex w-full flex-col border-l border-white/[0.1] bg-[#0A0A0D]/95 shadow-2xl backdrop-blur-2xl", wide ? "max-w-[620px]" : "max-w-[540px]")}
          >
            <div className="flex items-center justify-between gap-4 border-b border-white/[0.08] px-5 py-4">
              <div className="min-w-0">
                <p className="font-mono text-[10px] uppercase tracking-[0.18em] text-white/35">{eyebrow}</p>
                <h2 className="mt-1 truncate text-[16px] font-semibold tracking-tight text-white">{title}</h2>
              </div>
              <GlassButton onClick={onClose} className="h-8 w-8 shrink-0 px-0" aria-label="Close">
                <X className="h-4 w-4" />
              </GlassButton>
            </div>
            <div className="flex-1 overflow-y-auto px-5 py-5 thin-scrollbar">{children}</div>
          </motion.aside>
        </div>
      ) : null}
    </AnimatePresence>
  );
}

/* ---------------- Tactile luminous toggle ---------------- */
export function TactileToggle({
  checked,
  onChange,
  label,
  disabled = false,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={cn(
        "relative h-5 w-9 shrink-0 rounded-full border transition-all duration-200 disabled:opacity-50",
        checked
          ? "border-solar/50 bg-gradient-to-r from-solar/50 to-coral/50 shadow-[0_0_16px_-3px_rgba(245,158,11,0.55)]"
          : "border-white/12 bg-white/[0.05]",
      )}
    >
      <span
        className={cn(
          "absolute top-1/2 h-3.5 w-3.5 -translate-y-1/2 rounded-full transition-all duration-200",
          checked ? "left-[18px] bg-gradient-to-br from-amber-200 to-coral shadow-[0_0_8px_rgba(245,158,11,0.8)]" : "left-[3px] bg-white/40",
        )}
      />
    </button>
  );
}
