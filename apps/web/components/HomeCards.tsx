"use client";

/** The chat home (2026-12-21): daily brief, commitments, to-do and planner as cards. The person
 *  selects one or more and asks; the agent answers from that data (sent with the message).
 *  The cards are built from the person's data on the server with no AI call. */

import { useEffect, useState } from "react";
import { api, type ChatHome, type HomeCard, type HomeCardKey } from "@cos/api-client";

export const CARD_TITLES: Record<HomeCardKey, string> = {
  brief: "Daily brief",
  commitments: "Commitments",
  todo: "To-do",
  planner: "Planner",
};

const ICONS: Record<HomeCardKey, string> = {
  brief: "M4 5h16M4 10h16M4 15h10",
  commitments: "M7 12l3 3 7-7M4 4h16v16H4z",
  todo: "M9 6h11M9 12h11M9 18h11M4 6l1 1 2-2M4 12l1 1 2-2M4 18l1 1 2-2",
  planner: "M7 3v3M17 3v3M4 8h16M5 5h14a1 1 0 011 1v13a1 1 0 01-1 1H5a1 1 0 01-1-1V6a1 1 0 011-1z",
};

/** What is sent when the person selects cards and asks without typing. */
export function defaultQuestion(keys: HomeCardKey[]): string {
  const only = keys.length === 1 ? keys[0] : null;
  if (only === "brief") return "Walk me through today's brief: what matters most and what should I do about it?";
  if (only === "commitments") return "Go through my open commitments: what's overdue, what's at risk, and what should I chase?";
  if (only === "todo") return "Go through my to-do: what should I do first, and what can you take off my plate?";
  if (only === "planner") return "Plan my day: my meetings, clashes, and how to use my free time.";
  const names = keys.map((k) => CARD_TITLES[k].toLowerCase());
  const list = names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}` : names[0];
  return `Go through my ${list} together: what needs me first today, and what should I do next?`;
}

/** One-tap questions for the selected cards. */
export const QUICK_ASKS = ["What should I do first?", "Plan my day", "What can you take off my plate?"];

function Card({ card, selected, onToggle, disabled }: { card: HomeCard; selected: boolean; onToggle: () => void; disabled: boolean }) {
  const alert = (card.overdue ?? 0) > 0 || (card.clashes ?? 0) > 0;
  return (
    <button
      type="button"
      aria-pressed={selected}
      onClick={onToggle}
      disabled={disabled}
      className={`group flex min-h-[104px] flex-col rounded-lg border px-3.5 py-3 text-left transition ${
        selected ? "border-brand-400 bg-brand-50 ring-1 ring-brand-300" : "border-line bg-white hover:border-line-strong hover:bg-slate-50"
      } disabled:opacity-60`}
    >
      <span className="flex w-full items-center gap-2">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" className={`h-4 w-4 shrink-0 ${selected ? "text-brand-700" : "text-slate-500"}`} aria-hidden="true">
          <path d={ICONS[card.key]} />
        </svg>
        <span className={`min-w-0 flex-1 truncate text-[14px] font-medium ${selected ? "text-brand-900" : "text-slate-800"}`}>{card.title}</span>
        {card.key !== "brief" && (
          <span className={`shrink-0 rounded-full px-1.5 text-[12px] tabular-nums ${alert ? "bg-amber-100 text-amber-800" : "bg-slate-100 text-slate-600"}`}>{card.count}</span>
        )}
        <span
          aria-hidden="true"
          className={`flex h-4 w-4 shrink-0 items-center justify-center rounded border text-[10px] ${selected ? "border-brand-500 bg-brand-500 text-white" : "border-slate-300 bg-white text-transparent"}`}
        >
          ✓
        </span>
      </span>
      <span className="mt-1.5 block space-y-0.5">
        {card.preview.slice(0, 3).map((line, i) => (
          <span key={i} className={`block truncate text-[12.5px] ${i === 0 ? "text-slate-600" : "text-slate-500"}`}>
            {line}
          </span>
        ))}
      </span>
    </button>
  );
}

export function HomeCards({
  selected,
  onChange,
  onAsk,
  busy,
}: {
  selected: HomeCardKey[];
  onChange: (keys: HomeCardKey[]) => void;
  onAsk: (question: string) => void;
  busy: boolean;
}) {
  const [home, setHome] = useState<ChatHome | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    api
      .chatHome()
      .then((h) => live && setHome(h))
      .catch(() => live && setFailed(true));
    return () => {
      live = false;
    };
  }, []);
  if (failed) return null;
  const toggle = (key: HomeCardKey) => onChange(selected.includes(key) ? selected.filter((k) => k !== key) : [...selected, key]);
  return (
    <section aria-label="Your day" className="mt-5">
      <div className="mb-2">
        <h2 className="text-[13px] font-medium text-slate-500">Your day — select and ask</h2>
        {home?.headline && <p className="mt-0.5 text-[12.5px] text-amber-700">{home.headline}</p>}
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {home
          ? home.cards.map((c) => <Card key={c.key} card={c} selected={selected.includes(c.key)} onToggle={() => toggle(c.key)} disabled={busy} />)
          : (["brief", "commitments", "todo", "planner"] as HomeCardKey[]).map((k) => (
              <div key={k} className="min-h-[104px] animate-pulse rounded-lg border border-line bg-slate-50" aria-hidden="true" />
            ))}
      </div>
      {selected.length > 0 && (
        <div className="mt-2.5 flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => onAsk("")}
            disabled={busy}
            className="rounded-full bg-brand-600 px-3.5 py-1.5 text-[13px] font-medium text-white transition hover:bg-brand-700 disabled:opacity-60"
          >
            Ask about {selected.map((k) => CARD_TITLES[k]).join(" + ")}
          </button>
          {QUICK_ASKS.map((q) => (
            <button
              key={q}
              type="button"
              onClick={() => onAsk(q)}
              disabled={busy}
              className="rounded-full border border-line bg-white px-3 py-1.5 text-[13px] text-slate-600 transition hover:border-line-strong hover:text-slate-900"
            >
              {q}
            </button>
          ))}
          <span className="text-[12px] text-slate-400">or type your question above</span>
        </div>
      )}
    </section>
  );
}
