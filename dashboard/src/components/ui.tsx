"use client";

import type { ButtonHTMLAttributes, ReactNode } from "react";
import { AlertCircle, CheckCircle2, Clock3, Loader2, XCircle, Zap } from "lucide-react";
import { cn } from "@/lib/utils";
import { DRAFT_STATUS_LABEL, type DraftStatus } from "@/lib/types";

type ButtonVariant = "primary" | "ghost" | "danger" | "blue";

const variantClass: Record<ButtonVariant, string> = {
  primary: "btn-primary",
  ghost: "btn-ghost",
  danger: "btn-danger",
  blue: "btn-blue",
};

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  loading?: boolean;
}

export function Button({ variant = "ghost", loading = false, className, children, disabled, ...props }: ButtonProps) {
  return (
    <button className={cn(variantClass[variant], className)} disabled={disabled || loading} {...props}>
      {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
      {children}
    </button>
  );
}

const draftStatusStyles: Record<DraftStatus, string> = {
  waiting_ok: "border-amber-300/20 bg-amber-400/[0.12] text-amber-200 backdrop-blur-md",
  approved: "border-sky-300/20 bg-sky-400/[0.12] text-sky-200 backdrop-blur-md",
  scheduled: "border-[#FF6B2C]/25 bg-[#FF6B2C]/[0.14] text-[#FFB08A] backdrop-blur-md",
  posted: "border-emerald-300/25 bg-emerald-400/[0.14] text-emerald-200 backdrop-blur-md",
  rejected: "border-white/10 bg-black/45 text-white/45 backdrop-blur-md",
  review: "border-amber-300/25 bg-amber-400/[0.14] text-amber-200 backdrop-blur-md",
};

const draftStatusIcon: Record<DraftStatus, ReactNode> = {
  waiting_ok: <Clock3 className="h-3 w-3" />,
  approved: <Zap className="h-3 w-3" />,
  scheduled: <Zap className="h-3 w-3" />,
  posted: <CheckCircle2 className="h-3 w-3" />,
  rejected: <XCircle className="h-3 w-3" />,
  review: <Clock3 className="h-3 w-3" />,
};

export function DraftStatusChip({ status }: { status: DraftStatus }) {
  return (
    <span className={cn("inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[10px] font-semibold", draftStatusStyles[status])}>
      {draftStatusIcon[status]}
      {DRAFT_STATUS_LABEL[status]}
    </span>
  );
}

export function VelocityBadge({ value, className }: { value: number; className?: string }) {
  const safe = Number.isFinite(value) ? value : 0;
  return (
    <span className={cn("inline-flex items-center gap-1.5 rounded-full border border-amber-300/25 bg-amber-400/[0.12] px-2.5 py-1 text-[10px] font-bold text-amber-200 backdrop-blur-md", className)}>
      <Zap className="h-3 w-3 fill-amber-300 text-amber-300" />
      {safe.toFixed(1)}x niche views
    </span>
  );
}

export function Panel({ children, className }: { children: ReactNode; className?: string }) {
  return <section className={cn("panel", className)}>{children}</section>;
}

export function Toggle({ checked, onChange, label, disabled = false }: {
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
        "relative h-5 w-9 shrink-0 rounded-full border transition-colors duration-200 disabled:cursor-not-allowed disabled:opacity-50",
        checked ? "border-[#FF6B2C]/60 bg-[#FF6B2C]/35" : "border-white/10 bg-white/[0.04] hover:bg-white/[0.08]",
      )}
    >
      <span
        className={cn(
          "absolute top-1/2 h-3 w-3 -translate-y-1/2 rounded-full transition-all duration-200",
          checked ? "left-[18px] bg-[#FF6B2C]" : "left-1 bg-white/40",
        )}
      />
    </button>
  );
}

export function EmptyState({ icon, title, description, action }: {
  icon: ReactNode;
  title: string;
  description: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-white/[0.08] bg-white/[0.012] px-6 py-12 text-center">
      <div className="mb-3 grid h-12 w-12 place-items-center rounded-xl border border-white/[0.07] bg-white/[0.03] text-white/25">{icon}</div>
      <h3 className="text-[14px] font-semibold text-white/80">{title}</h3>
      <p className="mt-1.5 max-w-sm text-[12px] leading-relaxed text-white/35">{description}</p>
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  );
}

export type ToastKind = "success" | "error" | "info";

export function Toast({ kind, message, onClose }: { kind: ToastKind; message: string; onClose: () => void }) {
  const config = {
    success: { icon: <CheckCircle2 className="h-4 w-4 text-emerald-300" />, border: "border-emerald-300/20" },
    error: { icon: <AlertCircle className="h-4 w-4 text-red-300" />, border: "border-red-300/20" },
    info: { icon: <Zap className="h-4 w-4 text-[#FF6B2C]" />, border: "border-[#FF6B2C]/20" },
  }[kind];

  return (
    <div className={cn("pointer-events-auto flex w-[min(92vw,400px)] items-start gap-3 rounded-xl border bg-[#111114]/95 px-4 py-3 shadow-panel backdrop-blur-xl animate-rise", config.border)} role="status">
      <span className="mt-0.5 shrink-0">{config.icon}</span>
      <p className="flex-1 text-[12px] leading-relaxed text-white/80">{message}</p>
      <button type="button" onClick={onClose} className="text-white/25 transition hover:text-white/60" aria-label="Dismiss notification">
        <XCircle className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}
