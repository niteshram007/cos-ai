"use client";

import { useCallback, useEffect, useState } from "react";
import { Card } from "@/components/Authed";
import { Badge, ErrorBox, btn } from "@cos/ui";
import {
  api,
  errorText,
  type MindBaselines,
  type MindEpisode,
  type MindEvent,
  type MindPromise,
  type MindReflection,
  type MindRuleScore,
  type MindSituation,
  type MindState,
  type MindThought,
} from "@cos/api-client";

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

const OUTCOME: Partial<Record<NonNullable<MindThought["outcome"]>, { label: string; tone: "good" | "info" | "neutral" }>> = {
  acted: { label: "you acted on it", tone: "good" },
  opened: { label: "you opened it", tone: "info" },
  ignored: { label: "no response", tone: "neutral" },
};

function WhyList({ t }: { t: MindThought }) {
  const w = t.why;
  const lines: string[] = [];
  if (w.situation) lines.push(`About: ${w.situation}`);
  if (w.focus?.length) lines.push(`In focus because: ${w.focus.join("; ")}`);
  if (w.rule) lines.push(`Rule: ${w.rule.replace(/_/g, " ")}${w.confidence ? ` (link confidence ${Math.round(w.confidence * 100)}%)` : ""}`);
  for (const a of w.adjustments ?? []) lines.push(a);
  if (w.rule_text) lines.push(`Reworded by the model; the rule wrote: “${w.rule_text}”`);
  if (w.merged?.length) lines.push(`Combines: ${w.merged.map((m) => `“${m}”`).join(" + ")}`);
  for (const e of w.events ?? []) lines.push(`Noticed: ${e.subject} (${e.importance}: ${e.reasons.join(", ")})`);
  if (lines.length === 0) return <p className="mt-2 text-xs text-slate-500">No details recorded for this thought.</p>;
  return (
    <ul className="mt-2 space-y-0.5 border-l-2 border-slate-200 pl-3 text-xs text-slate-600">
      {lines.map((l, i) => (
        <li key={i}>{l}</li>
      ))}
    </ul>
  );
}

function ThoughtRow({ t, onDismiss }: { t: MindThought; onDismiss: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  const outcome = t.outcome ? OUTCOME[t.outcome] : undefined;
  const by =
    t.source === "rules" ? (t.why.voiced_by ? "reasoned, worded by the model" : "reasoned") : t.why.merged ? "model, combined" : "model";
  return (
    <li className={`flex gap-3 py-3 ${t.dismissed ? "opacity-50" : ""}`}>
      <div className="min-w-0 flex-1">
        <p className="text-sm text-slate-900">{t.text}</p>
        <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-slate-500">
          <Badge tone={KIND_TONE[t.kind]}>{t.kind}</Badge>
          <Meter value={t.salience} />
          <span title={t.source === "rules" ? `Built-in reasoning (${t.rule ?? "rule"}), no model` : "Written by the model"}>{by}</span>
          {t.surfaced && <Badge tone="warn">told you</Badge>}
          {outcome && <Badge tone={outcome.tone}>{outcome.label}</Badge>}
          <span>{ago(t.created_at)}</span>
          <button className="text-brand-700 hover:underline" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
            {open ? "Hide why" : "Why?"}
          </button>
        </div>
        {open && <WhyList t={t} />}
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

function dayLabel(iso: string): string {
  return new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "short" });
}

function DiaryEntry({ r }: { r: MindReflection }) {
  return (
    <li className="py-3">
      <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
        <span className="font-medium text-slate-700">{dayLabel(r.day)}</span>
        {!r.complete && <Badge tone="info">so far</Badge>}
        <span>{r.by_model ? "written with the model" : "built-in reflection"}</span>
      </div>
      <p className="mt-1 text-sm text-slate-900">{r.summary}</p>
      {r.lessons.length > 0 && (
        <ul className="mt-2 space-y-1">
          {r.lessons.map((l, i) => (
            <li key={i} className="flex gap-2 text-sm text-slate-700">
              <Badge tone={l.kind === "about_me" ? "warn" : "good"}>{l.kind === "about_me" ? "lesson" : "about you"}</Badge>
              <span>{l.text}</span>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

const EPISODE_WORD: Record<MindEpisode["kind"], string> = { meeting: "meeting", conversation: "chat", task: "task" };

function EpisodeRow({ e, onForget }: { e: MindEpisode; onForget: (id: string) => void }) {
  return (
    <li className="flex gap-3 py-2.5">
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
          <Badge tone="neutral">{EPISODE_WORD[e.kind]}</Badge>
          <span className="font-medium text-slate-800">{e.title}</span>
          <span>{e.when}</span>
        </div>
        <p className="mt-1 text-sm text-slate-700">{e.summary}</p>
        {e.people.length > 0 && <p className="mt-0.5 text-xs text-slate-500">With {e.people.join(", ")}</p>}
      </div>
      <button className={`${btn} self-start`} onClick={() => onForget(e.id)} title="Forget this memory (the meeting or chat itself is kept)">
        Forget
      </button>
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
  const focused = s.focus_rank !== null;
  return (
    <li className="py-2 text-sm">
      <div className="flex items-center gap-3">
        <Meter value={s.salience} />
        <div className="min-w-0 flex-1">
          <span className={`truncate ${focused ? "font-medium text-slate-900" : "text-slate-700"}`}>{s.title}</span>
          <span className="ml-2 text-xs text-slate-500">
            {s.event_ids.length} thing{s.event_ids.length === 1 ? "" : "s"} · {words.join(", ")}
          </span>
        </div>
        <span className="shrink-0 text-xs text-slate-400">{ago(s.updated_at)}</span>
      </div>
      {focused && s.why.reasons && s.why.reasons.length > 0 && <p className="mt-1 pl-[4.5rem] text-xs text-slate-500">{s.why.reasons.join(" · ")}</p>}
    </li>
  );
}

function RuleRow({ r }: { r: MindRuleScore }) {
  const verdict = r.quiet
    ? "quieter: often dismissed"
    : r.learning
      ? "still learning"
      : r.score >= 0.3
        ? "useful"
        : r.score <= -0.4
          ? "rarely useful: no alerts"
          : r.score < 0
            ? "less weight"
            : "neutral";
  const tone = r.quiet || (!r.learning && r.score <= -0.4) ? "warn" : !r.learning && r.score >= 0.3 ? "good" : "neutral";
  return (
    <li className="flex items-center gap-3 py-2 text-sm">
      <div className="min-w-0 flex-1">
        <span className="text-slate-800">{r.label}</span>
        <span className="ml-2 text-xs text-slate-500">
          {r.notes} note{r.notes === 1 ? "" : "s"}: {r.acted} acted on, {r.opened} opened, {r.dismissed} dismissed, {r.ignored} no response
        </span>
      </div>
      <Badge tone={tone}>{verdict}</Badge>
    </li>
  );
}

function usual(spread: { n: number; median?: number }, unit: string): string | null {
  return spread.median !== undefined ? `about ${Math.round(spread.median)} ${unit} (from ${spread.n})` : null;
}

function BaselineList({ b }: { b: MindBaselines }) {
  if (b.days < 7) return <p className="text-xs text-slate-500">Still learning what a normal week looks like ({b.days} of 7 days so far).</p>;
  const busiest = b.mail_per_hour.wd.reduce((best, v, h, all) => (v > all[best] ? h : best), 0);
  const items = [
    b.mail_per_hour.wd[busiest] > 0 ? `Important mail peaks around ${String(busiest).padStart(2, "0")}:00 on weekdays.` : null,
    usual(b.approval_hours, "hours") && `You usually decide an approval in ${usual(b.approval_hours, "hours")}.`,
    usual(b.task_minutes, "min") && `My tasks usually take ${usual(b.task_minutes, "min")}.`,
    b.brief_days_of_7 >= 3 ? `A morning brief was written on ${b.brief_days_of_7} of the last 7 days.` : null,
  ].filter(Boolean) as string[];
  return (
    <ul className="space-y-1 text-xs text-slate-600">
      {items.map((i) => (
        <li key={i}>{i}</li>
      ))}
    </ul>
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
          `; ${r.focus} in focus` +
          (r.voiced || r.merged ? `; the model reworded ${r.voiced} and combined ${r.merged} note${r.merged === 1 ? "" : "s"}` : "") +
          (r.skipped ? ` (model: ${r.skipped})` : "") +
          ".",
      );
      load();
    } catch (e) {
      setNote(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const reflectNow = async () => {
    setBusy(true);
    setNote(null);
    try {
      const r = await api.reflectNow();
      setNote(
        `Reflected on today: ${r.episodes} memor${r.episodes === 1 ? "y" : "ies"}` +
          (r.lessons ? `, ${r.lessons} lesson${r.lessons === 1 ? "" : "s"}` : "") +
          (r.facts ? `, ${r.facts} new fact${r.facts === 1 ? "" : "s"} in Memory` : "") +
          (r.skipped && r.skipped !== "nothing happened" ? ` (model: ${r.skipped})` : "") +
          ".",
      );
      load();
    } catch (e) {
      setNote(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const forget = async (id: string) => {
    try {
      await api.forgetEpisode(id);
      load();
    } catch (e) {
      setError(errorText(e));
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

  const focused = state?.situations.filter((s) => s.focus_rank !== null) ?? [];
  const background = state?.situations.filter((s) => s.focus_rank === null) ?? [];

  return (
    <>
      <div className="mb-2 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Mind</h1>
        <div className="flex gap-2">
          <button className={btn} onClick={() => void reflectNow()} disabled={busy || !state?.enabled} title="Look back on today so far">
            Reflect now
          </button>
          <button className={btn} onClick={() => void thinkNow()} disabled={busy || !state?.enabled}>
            {busy ? "Working…" : "Think now"}
          </button>
        </div>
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
            <Card title="Diary">
              <p className="mb-2 text-xs text-slate-500">
                Every night after {String(state.reflect_hour).padStart(2, "0")}:00 I look back on the day: what happened, what I learned, and
                which of my notes you found useless (I raise those less).
              </p>
              {state.diary.length === 0 ? (
                <p className="text-sm text-slate-500">No entries yet. The first one appears tomorrow morning, or press Reflect now.</p>
              ) : (
                <ul className="divide-y divide-slate-200">
                  {state.diary.map((r) => (
                    <DiaryEntry key={r.id} r={r} />
                  ))}
                </ul>
              )}
            </Card>
            <Card title="Thoughts">
              {state.thoughts.length === 0 ? (
                <p className="text-sm text-slate-500">No thoughts yet. They appear when something important happens.</p>
              ) : (
                <ul className="divide-y divide-slate-200">
                  {state.thoughts
                    .filter((t) => t.outcome !== "merged")
                    .map((t) => (
                    <ThoughtRow key={t.id} t={t} onDismiss={(id) => void dismiss(id)} />
                  ))}
                </ul>
              )}
            </Card>
          </div>
          <div className="flex flex-col gap-6 lg:col-span-2">
            <Card title="Memories">
              <p className="mb-2 text-xs text-slate-500">Meetings, chats and tasks I remember. I bring them up before you meet the same people again.</p>
              {state.episodes.length === 0 ? (
                <p className="text-sm text-slate-500">Nothing remembered yet.</p>
              ) : (
                <ul className="divide-y divide-slate-200">
                  {state.episodes.map((e) => (
                    <EpisodeRow key={e.id} e={e} onForget={(id) => void forget(id)} />
                  ))}
                </ul>
              )}
            </Card>
            <Card title="Focus">
              <p className="mb-2 text-xs text-slate-500">
                What has my attention now. I think about at most four things at once; the rest waits in the background until something about
                it changes.
              </p>
              {focused.length === 0 ? (
                <p className="text-sm text-slate-500">Nothing needs attention right now.</p>
              ) : (
                <ul className="divide-y divide-slate-200">
                  {focused.map((s) => (
                    <SituationRow key={s.id} s={s} />
                  ))}
                </ul>
              )}
              {state.goals.length > 0 && (
                <div className="mt-3">
                  <p className="text-xs font-medium text-slate-600">Keeping in mind</p>
                  <ul className="mt-1 space-y-0.5 text-xs text-slate-600">
                    {state.goals.slice(0, 8).map((g) => (
                      <li key={g.id}>
                        <span className="text-slate-400">{g.kind}</span> {g.label}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {background.length > 0 && (
                <details className="mt-3">
                  <summary className="cursor-pointer text-xs font-medium text-slate-600">In the background ({background.length})</summary>
                  <ul className="divide-y divide-slate-200 opacity-80">
                    {background.map((s) => (
                      <SituationRow key={s.id} s={s} />
                    ))}
                  </ul>
                </details>
              )}
            </Card>
            <Card title="What I've learned">
              <p className="mb-2 text-xs text-slate-500">
                What is normal for you, and how useful my notes have been. Notes you act on count for more; notes you dismiss or ignore count
                for less.
              </p>
              {state.baselines ? <BaselineList b={state.baselines} /> : <p className="text-xs text-slate-500">Nothing learned yet.</p>}
              {state.rules.length > 0 && (
                <ul className="mt-2 divide-y divide-slate-200">
                  {state.rules.map((r) => (
                    <RuleRow key={r.rule} r={r} />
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
