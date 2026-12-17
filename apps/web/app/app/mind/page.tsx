"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Card } from "@/components/Authed";
import { ErrorBox, btn, fmtAgo } from "@cos/ui";
import { api, errorText, type MindGoal, type MindPromise, type MindSituation, type MindState } from "@cos/api-client";

/* Mind, kept short: what the assistant is focused on, what it keeps in mind, and what it has
   promised to do. The background details (thoughts, diary, memories, baselines) stay in the API. */

const FOCUS_LIMIT = 4;
const GOALS_LIMIT = 8;

const KIND_WORD: Record<string, string> = {
  "meeting.soon": "meeting",
  "mail.important": "email",
  "commitment.overdue": "overdue commitment",
  "approval.new": "approval",
  "approval.waiting": "approval",
  "document.new": "document",
  "task.failed": "task",
};

// Only the reasons that read as plain facts; scores and internal states are left out.
const PLAIN_REASON = /^(a meeting starts|you owe something overdue|an approval has waited|a task failed)/;

function capitalise(s: string): string {
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function situationLine(s: MindSituation): string {
  const reason = s.why.reasons?.find((r) => PLAIN_REASON.test(r));
  if (reason) return `${capitalise(reason)} · updated ${fmtAgo(s.updated_at)}`;
  const what = Array.from(new Set(s.kinds.filter((k) => k in KIND_WORD).map((k) => KIND_WORD[k]))).join(", ");
  return `${what ? `${capitalise(what)} · ` : ""}updated ${fmtAgo(s.updated_at)}`;
}

function goalHref(g: MindGoal): string | null {
  const id = g.id.split(":")[1];
  if (!id) return null;
  if (g.kind === "commitment") return `/app/commitments?id=${encodeURIComponent(id)}`;
  if (g.kind === "meeting") return `/app/meetings/${encodeURIComponent(id)}`;
  return `/app/tasks/${encodeURIComponent(id)}`;
}

// Commitment labels end with "(you owe)" / "(owed to you)"; that goes on the second line instead.
function goalText(g: MindGoal): { label: string; line: string } {
  if (g.kind === "commitment") {
    const m = /^(.*) \((you owe|owed to you)\)$/.exec(g.label);
    return { label: m ? m[1] : g.label, line: m?.[2] === "owed to you" ? "Commitment owed to you" : "Commitment you owe" };
  }
  if (g.kind === "meeting") return { label: g.label, line: "Meeting today" };
  return { label: g.label, line: "Task in progress" };
}

function promiseLine(p: MindPromise): string {
  const when = (iso: string) =>
    new Date(iso).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  if (p.kind === "watch") {
    const what = p.watch_for.length ? `Watching for “${p.watch_for.join(" ")}”` : "Watching";
    return p.expires_at ? `${what} until ${when(p.expires_at)}` : what;
  }
  if (p.due_at) return `Reminder at ${when(p.due_at)}`;
  return "Reminder";
}

function Item({ title, line, href, action }: { title: string; line: string; href?: string | null; action?: React.ReactNode }) {
  return (
    <li className="flex items-start gap-3 py-2.5">
      <div className="min-w-0 flex-1">
        {href ? (
          <Link href={href} className="block truncate text-sm text-slate-900 hover:underline">
            {title}
          </Link>
        ) : (
          <p className="truncate text-sm text-slate-900">{title}</p>
        )}
        <p className="mt-0.5 truncate text-xs text-slate-500">{line}</p>
      </div>
      {action}
    </li>
  );
}

export default function MindPage() {
  const [state, setState] = useState<MindState | null>(null);
  const [error, setError] = useState<string | null>(null);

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

  const cancelPromise = async (id: string) => {
    try {
      await api.cancelPromise(id);
      load();
    } catch (e) {
      setError(errorText(e));
    }
  };

  const focus = (state?.situations ?? [])
    .filter((s) => s.focus_rank !== null)
    .sort((a, b) => (a.focus_rank ?? 0) - (b.focus_rank ?? 0))
    .slice(0, FOCUS_LIMIT);
  const goals = (state?.goals ?? []).slice(0, GOALS_LIMIT);
  const promises = (state?.promises ?? []).filter((p) => p.status === "open");

  return (
    <div className="mx-auto max-w-3xl">
      <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Mind</h1>
      <p className="mt-1 mb-6 text-sm text-slate-500">What the assistant is paying attention to on your behalf.</p>
      {error && (
        <div className="mb-4">
          <ErrorBox>{error}</ErrorBox>
        </div>
      )}
      {state === null ? (
        !error && <p className="text-sm text-slate-500">Loading…</p>
      ) : (
        <div className="flex flex-col gap-6">
          {!state.enabled && <p className="text-sm text-slate-500">Background awareness is turned off.</p>}
          <Card title="Focus">
            {focus.length === 0 ? (
              <p className="text-sm text-slate-500">Nothing needs attention right now.</p>
            ) : (
              <ul className="divide-y divide-slate-200">
                {focus.map((s) => (
                  <Item key={s.id} title={s.title} line={situationLine(s)} />
                ))}
              </ul>
            )}
          </Card>
          <Card title="Keeping in mind">
            {goals.length === 0 ? (
              <p className="text-sm text-slate-500">No meetings today, commitments due soon or tasks in progress.</p>
            ) : (
              <ul className="divide-y divide-slate-200">
                {goals.map((g) => {
                  const t = goalText(g);
                  return <Item key={g.id} title={t.label} line={t.line} href={goalHref(g)} />;
                })}
              </ul>
            )}
          </Card>
          <Card title="Promises">
            {promises.length === 0 ? (
              <p className="text-sm text-slate-500">No open promises. Ask in chat, for example “remind me at 4 to call Ravi”.</p>
            ) : (
              <ul className="divide-y divide-slate-200">
                {promises.map((p) => (
                  <Item
                    key={p.id}
                    title={p.text}
                    line={promiseLine(p)}
                    action={
                      <button className={`${btn} shrink-0`} onClick={() => void cancelPromise(p.id)}>
                        Cancel
                      </button>
                    }
                  />
                ))}
              </ul>
            )}
          </Card>
        </div>
      )}
    </div>
  );
}
