"use client";

import { useId } from "react";
import { brandMarkSvg } from "@/components/BrandMark";

export type OrbState = "idle" | "thinking" | "listening" | "speaking";

const LABEL: Record<OrbState, string> = {
  idle: "Ready",
  thinking: "Working",
  listening: "Listening",
  speaking: "Speaking",
};

/**
 * Chief of Staff's mark (a planet with its orbit in a deep-space tile). While the assistant is
 * working, listening or speaking, the planet's glow pulses; very small active marks (inline
 * loading indicators) show a simple spinner instead. The name is kept for the existing call sites.
 */
export function Orb({ state = "idle", size = 160 }: { state?: OrbState; size?: number }) {
  const id = useId();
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
  return (
    <span
      role="img"
      aria-label={active ? LABEL[state] : "Chief of Staff"}
      className="inline-flex shrink-0 overflow-hidden"
      style={{ width: size, height: size, borderRadius: size * 0.22 }}
      // Static markup generated from our own SVG (no user input).
      dangerouslySetInnerHTML={{ __html: brandMarkSvg(`m${id}`, size, active ? "animate-pulse" : "") }}
    />
  );
}
