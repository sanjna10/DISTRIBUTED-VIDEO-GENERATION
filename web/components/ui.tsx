import type { ReactNode } from "react";

export const fmtSeconds = (s?: number) => {
  if (s === undefined || s === null || Number.isNaN(s)) return "–";
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)}s`;
  const m = Math.floor(s / 60);
  return `${m}m ${String(Math.round(s % 60)).padStart(2, "0")}s`;
};

export const fmtUsd = (v?: number) =>
  v === undefined || v === null ? "–" : `$${v < 0.1 ? v.toFixed(3) : v.toFixed(2)}`;

export function fmtAgo(ts?: number, now = Date.now() / 1000) {
  if (!ts) return "";
  const d = Math.max(0, now - ts);
  if (d < 60) return "just now";
  if (d < 3600) return `${Math.floor(d / 60)}m ago`;
  if (d < 86400) return `${Math.floor(d / 3600)}h ago`;
  return `${Math.floor(d / 86400)}d ago`;
}

type Tone = "neutral" | "accent" | "ok" | "warn" | "bad";

const TONES: Record<Tone, string> = {
  neutral: "bg-panel-2 text-muted",
  accent: "bg-accent-soft text-accent",
  ok: "bg-ok-soft text-ok",
  warn: "bg-warn-soft text-warn",
  bad: "bg-bad-soft text-bad",
};

export function Badge({ tone = "neutral", children, live }: { tone?: Tone; children: ReactNode; live?: boolean }) {
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium ${TONES[tone]}`}>
      {live && <span className="pulse h-1.5 w-1.5 rounded-full bg-current" />}
      {children}
    </span>
  );
}

const STATUS_TONE: Record<string, Tone> = {
  queued: "neutral", planning: "accent", running: "accent", composing: "accent",
  done: "ok", failed: "bad", unknown: "neutral",
};

export function StatusBadge({ status }: { status: string }) {
  const live = ["planning", "running", "composing"].includes(status);
  return <Badge tone={STATUS_TONE[status] ?? "neutral"} live={live}>{status}</Badge>;
}

export function Panel({ title, right, children, className = "" }:
  { title?: ReactNode; right?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`rounded-xl border border-line bg-panel ${className}`}>
      {title && (
        <div className="flex items-center justify-between gap-2 border-b border-line px-4 py-2.5">
          <h2 className="text-sm font-semibold">{title}</h2>
          {right}
        </div>
      )}
      <div className="p-4">{children}</div>
    </section>
  );
}

export function Stat({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="min-w-0">
      <div className="text-xs text-muted">{label}</div>
      <div className="truncate text-lg font-semibold tabular-nums">{value}</div>
    </div>
  );
}
