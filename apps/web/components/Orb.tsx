"use client";

export type OrbState = "idle" | "thinking" | "listening" | "speaking";

const LABEL: Record<OrbState, string> = {
  idle: "Ready",
  thinking: "Thinking",
  listening: "Listening",
  speaking: "Speaking",
};

/** The agent's presence and COS AI's brand mark: a living orb whose motion follows what it is doing. */
export function Orb({ state = "idle", size = 160 }: { state?: OrbState; size?: number }) {
  const active = state !== "idle";
  const cyan = state === "listening" || state === "speaking";
  return (
    <div
      role="img"
      aria-label={`Agent status: ${LABEL[state]}`}
      className="relative shrink-0"
      style={{ width: size, height: size }}
    >
      {/* Halo */}
      <div
        className={`absolute -inset-[25%] rounded-full blur-2xl transition-colors duration-700 animate-orb-breathe ${
          cyan ? "bg-glow-400/25" : "bg-brand-400/20"
        }`}
        style={{ animationDuration: active ? "1.6s" : "5s" }}
      />
      {/* Spinning energy ring */}
      <div
        className={`absolute inset-0 rounded-full ${active ? "animate-orb-spin-fast" : "animate-orb-spin"}`}
        style={{
          background: cyan
            ? "conic-gradient(from 0deg, #16c6ee, #8cf2ff, #7c5cff, #16c6ee)"
            : "conic-gradient(from 0deg, #7c5cff, #46e3ff, #a38cff, #5536dc, #7c5cff)",
          mask: "radial-gradient(farthest-side, transparent calc(100% - 3px), #000 calc(100% - 2px))",
          WebkitMask: "radial-gradient(farthest-side, transparent calc(100% - 3px), #000 calc(100% - 2px))",
          opacity: 0.9,
        }}
      />
      {/* Core sphere */}
      <div
        className="absolute inset-[7%] overflow-hidden rounded-full"
        style={{
          background:
            "radial-gradient(circle at 32% 28%, rgb(255 255 255 / 0.95), transparent 30%), radial-gradient(circle at 50% 55%, #f1edff 0%, #cfc3ff 75%, #b3a2ff 100%)",
          boxShadow: "inset 0 0 18px rgb(124 92 255 / 0.35), inset 0 -6px 14px rgb(22 198 238 / 0.22), 0 1px 3px rgb(85 54 220 / 0.18)",
        }}
      >
        <div
          className={`absolute -inset-1/4 opacity-60 ${active ? "animate-orb-spin-fast" : "animate-orb-spin"}`}
          style={{
            background: cyan
              ? "conic-gradient(from 90deg, transparent, rgb(22 198 238 / 0.6), transparent 40%, rgb(124 92 255 / 0.45), transparent 75%)"
              : "conic-gradient(from 90deg, transparent, rgb(106 74 245 / 0.55), transparent 40%, rgb(22 198 238 / 0.35), transparent 75%)",
            filter: `blur(${Math.max(2, size / 16)}px)`,
            animationDirection: "reverse",
          }}
        />
        {state === "thinking" && (
          <div className="absolute inset-[30%] rounded-full bg-brand-500/40 blur-md animate-orb-breathe" style={{ animationDuration: "0.9s" }} />
        )}
      </div>
    </div>
  );
}

export function orbLabel(state: OrbState): string {
  return LABEL[state];
}
