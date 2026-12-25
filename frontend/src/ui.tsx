/**
 * Shared UI primitives styled with Tailwind v4 saffron tokens and dark-mode variants
 * (Button, Card, Badge, Input, VegMark, SpiceMeter 0-5, Stepper, Spinner, ConfirmDialog).
 */
import React from "react";
import { Flame, Loader2, Minus, Plus } from "lucide-react";
import type { VegType } from "./api";

export function Button({
  variant = "primary",
  size = "md",
  className = "",
  disabled,
  children,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "ghost" | "danger";
  size?: "sm" | "md";
}) {
  const base =
    "inline-flex items-center justify-center gap-1.5 rounded-xl font-medium transition cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed";
  const sizes = {
    sm: "px-3 py-1.5 text-xs",
    md: "px-4 py-2 text-sm",
  };
  const variants = {
    primary: "bg-saffron-600 text-white hover:bg-saffron-700 dark:bg-saffron-500 dark:hover:bg-saffron-600",
    secondary:
      "bg-white dark:bg-stone-800 text-stone-800 dark:text-stone-100 border border-stone-200 dark:border-stone-700 hover:bg-stone-50 dark:hover:bg-stone-700",
    ghost: "bg-transparent text-stone-600 dark:text-stone-300 hover:bg-stone-100 dark:hover:bg-stone-800",
    danger: "bg-red-600 text-white hover:bg-red-700",
  };
  return (
    <button
      disabled={disabled}
      className={`${base} ${sizes[size]} ${variants[variant]} ${className}`}
      {...props}
    >
      {children}
    </button>
  );
}

export function Card({
  className = "",
  children,
}: {
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div
      className={`rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/80 dark:border-stone-800 shadow-sm ${className}`}
    >
      {children}
    </div>
  );
}

export function Badge({
  tone = "neutral",
  className = "",
  children,
}: {
  tone?: "neutral" | "saffron" | "green" | "amber" | "red";
  className?: string;
  children: React.ReactNode;
}) {
  const tones = {
    neutral: "bg-stone-100 dark:bg-stone-800 text-stone-700 dark:text-stone-300",
    saffron: "bg-saffron-100 dark:bg-saffron-900/50 text-saffron-700 dark:text-saffron-300",
    green: "bg-emerald-50 dark:bg-emerald-950/60 text-emerald-700 dark:text-emerald-300 border border-emerald-200/60 dark:border-emerald-800/60",
    amber: "bg-amber-50 dark:bg-amber-950/60 text-amber-800 dark:text-amber-300 border border-amber-200/60 dark:border-amber-800/60",
    red: "bg-red-50 dark:bg-red-950/60 text-red-700 dark:text-red-300 border border-red-200/60 dark:border-red-800/60",
  };
  return (
    <span
      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium ${tones[tone]} ${className}`}
    >
      {children}
    </span>
  );
}

export function Input({
  className = "",
  ...props
}: React.InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input
      className={`w-full rounded-xl border border-stone-200 dark:border-stone-700 bg-white dark:bg-stone-800 px-3 py-2 text-sm text-stone-900 dark:text-stone-100 placeholder:text-stone-400 dark:placeholder:text-stone-500 focus:border-saffron-500 focus:outline-none focus:ring-2 focus:ring-saffron-100 dark:focus:ring-saffron-900/40 ${className}`}
      {...props}
    />
  );
}

export function VegMark({ vegType }: { vegType: VegType }) {
  const color =
    vegType === "veg"
      ? "border-emerald-600 text-emerald-600"
      : vegType === "egg"
        ? "border-amber-500 text-amber-500"
        : "border-red-600 text-red-600";
  const dot =
    vegType === "veg"
      ? "bg-emerald-600"
      : vegType === "egg"
        ? "bg-amber-500"
        : "bg-red-600";
  return (
    <span
      title={vegType === "veg" ? "Vegetarian" : vegType === "egg" ? "Contains egg" : "Non-veg"}
      className={`inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-sm border ${color}`}
    >
      <span className={`h-2 w-2 rounded-full ${dot}`} />
    </span>
  );
}

/** Render flame icons for the dataset's full 0–5 spice scale ("No spice" for level 0). */
export function SpiceMeter({ level }: { level: number }) {
  const clamped = Math.max(0, Math.min(5, Math.round(level)));
  if (clamped === 0) {
    return (
      <span className="text-[11px] text-stone-400" title="Spice level 0 of 5">
        No spice
      </span>
    );
  }
  return (
    <span
      className="inline-flex items-center gap-0.5"
      title={`Spice level ${clamped} of 5`}
      aria-label={`Spice level ${clamped} out of 5`}
    >
      {Array.from({ length: clamped }).map((_, i) => (
        <Flame key={i} className="h-3 w-3 text-saffron-500 fill-saffron-500" />
      ))}
    </span>
  );
}

/** Quantity control bounded to 0..20 to match backend `MAX_ITEM_QTY` (0 removes the line). */
export function Stepper({
  value,
  onChange,
  disabled,
}: {
  value: number;
  onChange: (next: number) => void;
  disabled?: boolean;
}) {
  return (
    <div className="inline-flex items-center rounded-xl border border-stone-200 dark:border-stone-700 bg-white dark:bg-stone-800">
      <button
        type="button"
        disabled={disabled}
        onClick={() => onChange(Math.max(0, value - 1))}
        className="p-1.5 text-stone-600 dark:text-stone-300 hover:text-saffron-700 dark:hover:text-saffron-400 disabled:opacity-40 cursor-pointer"
        aria-label="Decrease quantity"
      >
        <Minus className="h-3.5 w-3.5" />
      </button>
      <span className="min-w-[1.75rem] text-center text-xs font-semibold tabular-nums text-stone-900 dark:text-stone-100">
        {value}
      </span>
      <button
        type="button"
        disabled={disabled || value >= 20}
        onClick={() => onChange(Math.min(20, value + 1))}
        className="p-1.5 text-stone-600 dark:text-stone-300 hover:text-saffron-700 dark:hover:text-saffron-400 disabled:opacity-40 cursor-pointer"
        aria-label="Increase quantity"
      >
        <Plus className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}

export function Spinner({ label }: { label?: string }) {
  return (
    <div className="inline-flex items-center gap-2 text-xs text-stone-500">
      <Loader2 className="h-4 w-4 animate-spin text-saffron-600" />
      {label && <span>{label}</span>}
    </div>
  );
}

/** Blocking modal dialog used to confirm destructive or sensitive actions (e.g. replace cart, cancel). */
export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = "Confirm",
  cancelLabel = "Cancel",
  danger,
  busy,
  onConfirm,
  onCancel,
}: {
  open: boolean;
  title: string;
  description: string;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
      <Card className="w-full max-w-sm p-5 space-y-4">
        <div className="space-y-1">
          <h3 className="text-base font-semibold text-stone-900 dark:text-stone-100">{title}</h3>
          <p className="text-sm text-stone-600 dark:text-stone-400">{description}</p>
        </div>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onCancel} disabled={busy}>
            {cancelLabel}
          </Button>
          <Button
            variant={danger ? "danger" : "primary"}
            onClick={onConfirm}
            disabled={busy}
          >
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : confirmLabel}
          </Button>
        </div>
      </Card>
    </div>
  );
}
