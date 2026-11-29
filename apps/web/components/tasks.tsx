"use client";

import type { Device, DevicePlatform, TaskState, TaskStep } from "@cos/api-client";
import { Badge } from "@cos/ui";

type Tone = "neutral" | "good" | "warn" | "bad" | "info";

// Mirrors the task state machine in docs/PLATFORM_PLAN.md §3.
export const STATE_META: Record<TaskState, { label: string; tone: Tone }> = {
  created: { label: "Created", tone: "neutral" },
  planning: { label: "Planning", tone: "info" },
  ready: { label: "Ready", tone: "info" },
  running: { label: "Running", tone: "info" },
  awaiting_approval: { label: "Awaiting approval", tone: "warn" },
  paused: { label: "Paused", tone: "warn" },
  failed: { label: "Failed", tone: "bad" },
  retry: { label: "Retrying", tone: "warn" },
  completed: { label: "Completed", tone: "good" },
  rejected: { label: "Rejected", tone: "bad" },
  cancelled: { label: "Cancelled", tone: "neutral" },
};

export function StateBadge({ state }: { state: TaskState | string }) {
  const meta = STATE_META[state as TaskState] ?? { label: state, tone: "neutral" as Tone };
  return <Badge tone={meta.tone}>{meta.label}</Badge>;
}

export const STEP_TONE: Record<TaskStep["state"], string> = {
  pending: "bg-slate-300 dark:bg-slate-700",
  running: "bg-brand-600 animate-pulse",
  done: "bg-emerald-500",
  failed: "bg-rose-500",
  awaiting_approval: "bg-amber-500",
  skipped: "bg-slate-200 dark:bg-slate-800",
};

/** Which controls a task in this state offers (server enforces the real transitions). */
export function availableActions(state: TaskState | string): ("pause" | "resume" | "cancel" | "retry")[] {
  switch (state) {
    case "created":
    case "planning":
    case "ready":
    case "running":
    case "retry":
      return ["pause", "cancel"];
    case "awaiting_approval":
      return ["cancel"];
    case "paused":
      return ["resume", "cancel"];
    case "failed":
      return ["retry", "cancel"];
    default:
      return [];
  }
}

export const PLATFORM_LABELS: Record<DevicePlatform, string> = {
  macos: "macOS",
  windows: "Windows",
  linux: "Linux",
  android: "Android",
  ios: "iOS",
  wearos: "Wear OS",
};

export function DeviceIcon({ kind }: { kind: Device["kind"] }) {
  const common = { width: 18, height: 18, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: 2, "aria-hidden": true };
  if (kind === "watch")
    return (
      <svg {...common}>
        <rect x="6" y="6" width="12" height="12" rx="3" />
        <path d="M9 6l1-3h4l1 3M9 18l1 3h4l1-3" />
      </svg>
    );
  if (kind === "mobile")
    return (
      <svg {...common}>
        <rect x="7" y="2" width="10" height="20" rx="2" />
        <path d="M11 18h2" />
      </svg>
    );
  return (
    <svg {...common}>
      <rect x="3" y="4" width="18" height="12" rx="2" />
      <path d="M8 20h8M12 16v4" />
    </svg>
  );
}

export const ACTION_LABELS = { pause: "Pause", resume: "Resume", cancel: "Cancel", retry: "Retry" } as const;

const SPIN_STATES = ["created", "planning", "ready", "running"];
const WAIT_STATES = ["awaiting_approval", "paused", "retry"];
const BAD_STATES = ["failed", "rejected"];

/** Compact status glyph: spinner while working, amber while waiting, ✓ done, ✕ failed. */
export function TaskStatusIcon({ state, className = "h-3.5 w-3.5" }: { state: TaskState | string; className?: string }) {
  const label = STATE_META[state as TaskState]?.label ?? state;
  if (SPIN_STATES.includes(state))
    return <span role="img" aria-label={label} className={`${className} block shrink-0 animate-spin rounded-full border-2 border-brand-200 border-t-brand-600`} />;
  if (WAIT_STATES.includes(state))
    return (
      <span role="img" aria-label={label} className={`${className} flex shrink-0 items-center justify-center`}>
        <span className="h-2 w-2 rounded-full bg-amber-400 ring-3 ring-amber-100" />
      </span>
    );
  if (state === "completed")
    return (
      <svg role="img" aria-label={label} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" className={`${className} shrink-0 text-emerald-600`}>
        <path d="m5 12.5 4.5 4.5L19 7.5" />
      </svg>
    );
  if (BAD_STATES.includes(state))
    return (
      <svg role="img" aria-label={label} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" className={`${className} shrink-0 text-rose-600`}>
        <path d="M6.5 6.5l11 11M17.5 6.5l-11 11" />
      </svg>
    );
  return <span role="img" aria-label={label} className={`${className} flex shrink-0 items-center justify-center`}><span className="h-2 w-2 rounded-full bg-slate-300" /></span>;
}
