"use client";

export type OrbState = "idle" | "thinking" | "listening" | "speaking";

const LABEL: Record<OrbState, string> = {
  idle: "Ready",
  thinking: "Working",
  listening: "Listening",
  speaking: "Speaking",
};

/**
 * Chief of Staff's mark: a plain monogram. While the assistant is working, listening or
 * speaking, a thin ring around it shows activity (small sizes show a simple spinner instead).
 * The name is kept for the existing call sites.
 */
export function Orb({ state = "idle", size = 160 }: { state?: OrbState; size?: number }) {
  const active = state !== "idle";
  if (active && size <= 16) {
    return (
      <span
        role="img"
        aria-label={LABEL[state]}
        className="inline-block shrink-0 animate-spin rounded-full border-2 border-slate-300 border-t-brand-600"
        style={{ width: size, height: size }}
      />
    );
  }
  const ring = Math.max(2, Math.round(size / 14));
  return (
    <span
      role="img"
      aria-label={active ? LABEL[state] : "Chief of Staff"}
      className="relative inline-flex shrink-0 items-center justify-center"
      style={{ width: size, height: size }}
    >
      {active && (
        <span
          aria-hidden="true"
          className="absolute animate-pulse rounded-[28%] border-brand-300"
          style={{ inset: -ring * 1.5, borderWidth: ring }}
        />
      )}
      <span
        aria-hidden="true"
        className="flex h-full w-full items-center justify-center rounded-[24%] bg-brand-800 font-semibold tracking-tight text-white select-none"
        style={{ fontSize: Math.max(7, size * 0.4), letterSpacing: "-0.02em" }}
      >
        {size >= 14 ? "CS" : ""}
      </span>
    </span>
  );
}
