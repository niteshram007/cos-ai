"use client";

import { useCallback, useEffect, useState } from "react";
import { Card } from "@/components/Authed";
import { Badge, ErrorBox, btn } from "@cos/ui";
import { api, errorText, type MindEvent, type MindPromise, type MindSituation, type MindState, type MindThought } from "@cos/api-client";

const KIND_TONE: Record<MindThought["kind"], "info" | "warn" | "good" | "neutral"> = {
  concern: "warn",
  intention: "good",
  observation: "info",
  question: "neutral",
};

function ago(iso: string): string {
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(iso).toLocaleDateString();
}

function Meter({ value, threshold }: { value: number; threshold?: number }) {
  const strong = threshold === undefined || value >= threshold;
  return (
    <span className="inline-flex items-center gap-1.5" title={`Importance ${value}/100`}>
      <span className="h-1.5 w-12 overflow-hidden rounded-full bg-slate-200">
        <span className={`block h-full rounded-full ${strong ? "bg-brand-600" : "bg-slate-400"}`} style={{ width: `${value}%` }} />
      </span>
      <span className="tabular-nums text-[11px] text-slate-500">{value}</span>
    </span>
  );
}

function ThoughtRow({ t, onDismiss }: { t: MindThought; onDismiss: (id: string) => void }) {
  return (
    <li className={`flex gap-3 py-3 ${t.dismissed ? "opacity-50" : ""}`}>
      <div className="min-w-0 flex-1">
        <p className="text-sm text-slate-900">{t.text}</p>
        <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-slate-500">
          <Badge tone={KIND_TONE[t.kind]}>{t.kind}</Badge>
          <Meter value={t.salience} />
          <span title={t.source === "rules" ? `Built-in reasoning (${t.rule ?? "rule"}), no model` : "Written by the model"}>
            {t.source === "rules" ? "reasoned" : "model"}
          </span>
          {t.surfaced && <Badge tone="warn">told you</Badge>}
          <span>{ago(t.created_at)}</span>
        </div>
      </div>
      {!t.dismissed && (
        <button className={`${btn} self-start`} onClick={() => onDismiss(t.id)} title="Not useful: keep it out of the chat's awareness">
          Dismiss
        </button>
      )}
    </li>
  );
}

const AUTONOMY: Record<MindState["autonomy"], string> = {
  suggest: "When a promise comes with work to do, I only offer to start it.",
  ask: "When a promise comes with work to do, I prepare it and wait for you to approve the plan.",
  auto: "When a promise comes with work to do, I start it myself (risky steps still ask you).",
};

function PromiseRow({ p, onCancel }: { p: MindPromise; onCancel: (id: string) => void }) {
  const open = p.status === "open";
  const when = p.due_at
    ? new Date(p.due_at).toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })
    : null;
  return (
    <li className={`flex gap-3 py-3 ${open ? "" : "opacity-60"}`}>
      <div className="min-w-0 flex-1">
        <p className="text-sm text-slate-900">{p.text}</p>
        <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-slate-500">
          <Badge tone={p.kind === "watch" ? "info" : "neutral"}>{p.kind === "watch" ? "watching" : "reminder"}</Badge>
          {when && <span>{open ? "at" : "was due"} {when}</span>}
          {p.kind === "watch" && <span>for “{p.watch_for.join(" ")}”</span>}
          {p.task_goal && <Badge tone="good">with work</Badge>}
          {!open && <Badge tone={p.status === "done" ? "good" : "neutral"}>{p.status === "done" ? "kept" : p.status}</Badge>}
          {p.result && !open && <span className="truncate">{p.result}</span>}
        </div>
      </div>
      {open && (
        <button className={`${btn} self-start`} onClick={() => onCancel(p.id)}>
          Cancel
        </button>
      )}
    </li>
  );
}

const KIND_WORD: Record<string, string> = {
  "meeting.soon": "meeting",
  "mail.important": "email",
  "commitment.overdue": "overdue",
  "approval.new": "approval",
  "approval.waiting": "approval",
  "document.new": "document",
};

function SituationRow({ s }: { s: MindSituation }) {
  const words = Array.from(new Set(s.kinds.map((k) => KIND_WORD[k] ?? k.split(".")[0])));
  return (
    <li className="flex items-center gap-3 py-2 text-sm">
      <Meter value={s.salience} />
      <div className="min-w-0 flex-1">
        <span className="truncate text-slate-800">{s.title}</span>
        <span className="ml-2 text-xs text-slate-500">
          {s.event_ids.length} thing{s.event_ids.length === 1 ? "" : "s"} · {words.join(", ")}
        </span>
      </div>
      <span className="shrink-0 text-xs text-slate-400">{ago(s.updated_at)}</span>
    </li>
  );
}

function EventRow({ e, threshold }: { e: MindEvent; threshold: number }) {
  return (
    <li className="flex items-center gap-3 py-2 text-sm">
      <Meter value={e.salience} threshold={threshold} />
      <div className="min-w-0 flex-1">
        <span className="truncate text-slate-800">{e.subject}</span>
        <span className="ml-2 text-xs text-slate-500">{e.reasons.join(" · ")}</span>
      </div>
      <span className="shrink-0 text-xs text-slate-400">{ago(e.occurred_at)}</span>
    </li>
  );
}

export default function MindPage() {
  const [state, setState] = useState<MindState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .mind()
      .then((s) => {
        setState(s);
        setError(null);
      })
      .catch((e) => setError(errorText(e)));
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 60_000);
    return () => clearInterval(timer);
  }, [load]);

  const thinkNow = async () => {
    setBusy(true);
    setNote(null);
    try {
      const r = await api.mindPulse();
      setNote(
        `Noticed ${r.noticed} new thing${r.noticed === 1 ? "" : "s"}, ${r.thoughts} thought${r.thoughts === 1 ? "" : "s"}` +
          (r.kept ? `, kept ${r.kept} promise${r.kept === 1 ? "" : "s"}` : "") +
          (r.skipped && r.skipped !== "rules filled this pulse" ? ` (model: ${r.skipped})` : "") +
          ".",
      );
      load();
    } catch (e) {
      setNote(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const cancelPromise = async (id: string) => {
    try {
      await api.cancelPromise(id);
      load();
    } catch (e) {
      setError(errorText(e));
    }
  };

  const dismiss = async (id: string) => {
    try {
      await api.dismissThought(id);
      load();
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <>
      <div className="mb-2 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Mind</h1>
        <button className={btn} onClick={() => void thinkNow()} disabled={busy || !state?.enabled}>
          {busy ? "Thinking…" : "Think now"}
        </button>
      </div>
      <p className="mb-6 max-w-2xl text-sm text-slate-500">
        What I notice and think about in the background. I check every {state?.pulse_minutes ?? 5} minutes, think only about what
        matters, and tell you when something needs you now. My recent thoughts are part of what I know when you chat with me.
      </p>
      {state && (
        <p className="mb-4 text-xs text-slate-500">
          {!state.enabled
            ? "Background awareness is turned off."
            : !state.thinking_available
              ? "Thinking with built-in reasoning only (no model configured)."
              : `Built-in reasoning plus the model. Model spend today: $${state.spent_today_usd.toFixed(3)} of $${state.budget_usd.toFixed(2)}.`}
          {note && <span className="ml-2 text-slate-700">{note}</span>}
        </p>
      )}
      {error && (
        <div className="mb-4">
          <ErrorBox>{error}</ErrorBox>
        </div>
      )}
      {state === null ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-5">
          <div className="flex flex-col gap-6 lg:col-span-3">
            <Card title="Promises">
              <p className="mb-2 text-xs text-slate-500">{AUTONOMY[state.autonomy]} Ask me in chat to remind you or to watch for something.</p>
              {state.promises.length === 0 ? (
                <p className="text-sm text-slate-500">No promises yet. Try “remind me at 4 to call Ravi” or “tell me when the Acme contract arrives”.</p>
              ) : (
                <ul className="divide-y divide-slate-200">
                  {state.promises.map((p) => (
                    <PromiseRow key={p.id} p={p} onCancel={(id) => void cancelPromise(id)} />
                  ))}
                </ul>
              )}
            </Card>
            <Card title="Thoughts">
              {state.thoughts.length === 0 ? (
                <p className="text-sm text-slate-500">No thoughts yet. They appear when something important happens.</p>
              ) : (
                <ul className="divide-y divide-slate-200">
                  {state.thoughts.map((t) => (
                    <ThoughtRow key={t.id} t={t} onDismiss={(id) => void dismiss(id)} />
                  ))}
                </ul>
              )}
            </Card>
          </div>
          <div className="flex flex-col gap-6 lg:col-span-2">
            <Card title="Situations">
              {state.situations.length === 0 ? (
                <p className="text-sm text-slate-500">Nothing going on right now.</p>
              ) : (
                <ul className="divide-y divide-slate-200">
                  {state.situations.map((s) => (
                    <SituationRow key={s.id} s={s} />
                  ))}
                </ul>
              )}
            </Card>
            <Card title="Noticed">
              {state.events.length === 0 ? (
                <p className="text-sm text-slate-500">Nothing noticed yet.</p>
              ) : (
                <ul className="divide-y divide-slate-200">
                  {state.events.map((e) => (
                    <EventRow key={e.id} e={e} threshold={state.think_threshold} />
                  ))}
                </ul>
              )}
            </Card>
          </div>
        </div>
      )}
    </>
  );
}
