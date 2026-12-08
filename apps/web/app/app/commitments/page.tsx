"use client";

import { useCallback, useEffect, useState } from "react";
import { Card } from "@/components/Authed";
import { Badge, ErrorBox, btn, btnPrimary, dueTone, input, localToday } from "@cos/ui";
import { api, ApiError, errorText, type Commitment } from "@cos/api-client";

type Lists = Record<"i_owe" | "owed_to_me", Commitment[]>;

function Row({ c, today, onChange }: { c: Commitment; today: string; onChange: (id: string, status: Commitment["status"]) => void }) {
  const tone = c.status === "open" ? dueTone(c.due_date, today) : "neutral";
  const [reminder, setReminder] = useState<string | null>(null);
  const remind = async () => {
    try {
      let r;
      try {
        r = await api.remindCommitment(c.id);
      } catch (e) {
        const detail = e instanceof ApiError ? String(e.detail ?? "") : "";
        if (!detail.startsWith("confirm_address:")) throw e;
        // The address came from someone else's message: the user types it to confirm.
        const typed = window.prompt(
          `To send a reminder to ${c.counterparty ?? "this person"}, type their email address to confirm it (expected: ${detail.slice(16)}).`,
        );
        if (!typed) return;
        r = await api.remindCommitment(c.id, typed.trim());
      }
      setReminder(`Reminder to ${r.to.join(", ")} is waiting in Approvals.`);
    } catch (e) {
      setReminder(errorText(e));
    }
  };
  return (
    <li className="flex gap-3 py-3">
      <div className="min-w-0 flex-1">
        <div className={`text-sm ${c.status !== "open" ? "text-slate-400 line-through" : ""}`}>{c.description}</div>
        <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-slate-500">
          {c.counterparty && <span>{c.direction === "i_owe" ? "to" : "from"} {c.counterparty}</span>}
          {c.due_date && (
            <Badge tone={tone}>
              {tone === "bad" ? "Overdue · " : ""}due {c.due_date}
            </Badge>
          )}
          {c.origin === "meeting" && <Badge tone="info">Meeting</Badge>}
          {reminder && <span className="text-slate-600">{reminder}</span>}
          {c.source && (
            <a href={c.source.web_link ?? undefined} target="_blank" rel="noreferrer" className="truncate hover:underline">
              {c.source.subject ?? c.source.source}
            </a>
          )}
        </div>
      </div>
      {c.status === "open" ? (
        <div className="flex shrink-0 flex-col gap-1 self-start sm:flex-row">
          {c.direction === "owed_to_me" && (
            <button className={btn} onClick={() => void remind()} title="Queue a polite reminder email for your approval">
              Remind
            </button>
          )}
          <button className={btn} onClick={() => onChange(c.id, "done")}>
            Done
          </button>
          <button className={btn} onClick={() => onChange(c.id, "dismissed")} title="Not a real commitment">
            Dismiss
          </button>
        </div>
      ) : (
        <button className={`${btn} self-start`} onClick={() => onChange(c.id, "open")}>
          Reopen
        </button>
      )}
    </li>
  );
}

function AddForm({ onAdded }: { onAdded: () => void }) {
  const [direction, setDirection] = useState<Commitment["direction"]>("i_owe");
  const [description, setDescription] = useState("");
  const [who, setWho] = useState("");
  const [due, setDue] = useState("");
  const [error, setError] = useState<string | null>(null);
  return (
    <form
      className="grid grid-cols-1 gap-2 sm:grid-cols-[auto_1fr_10rem_10rem_auto]"
      onSubmit={async (e) => {
        e.preventDefault();
        if (!description.trim()) return;
        setError(null);
        try {
          await api.createCommitment({
            direction,
            description: description.trim(),
            counterparty_name: who.trim() || null,
            due_date: due || null,
          });
          setDescription("");
          setWho("");
          setDue("");
          onAdded();
        } catch (err) {
          setError(errorText(err));
        }
      }}
    >
      <select aria-label="Direction" value={direction} onChange={(e) => setDirection(e.target.value as Commitment["direction"])} className={input}>
        <option value="i_owe">I owe</option>
        <option value="owed_to_me">Owed to me</option>
      </select>
      <input aria-label="What" placeholder="What is owed…" value={description} onChange={(e) => setDescription(e.target.value)} maxLength={1000} className={input} />
      <input aria-label="Who" placeholder="Who" value={who} onChange={(e) => setWho(e.target.value)} maxLength={256} className={input} />
      <input aria-label="Due date" type="date" value={due} onChange={(e) => setDue(e.target.value)} className={input} />
      <button type="submit" className={btnPrimary} disabled={!description.trim()}>
        Add
      </button>
      {error && (
        <div className="sm:col-span-5">
          <ErrorBox>{error}</ErrorBox>
        </div>
      )}
    </form>
  );
}

function Commitments() {
  const [status, setStatus] = useState<"open" | "done">("open");
  const [lists, setLists] = useState<Lists | null>(null);
  const [error, setError] = useState<string | null>(null);
  const today = localToday();

  const load = useCallback(() => {
    api
      .commitments(status)
      .then((r) => setLists({ i_owe: r.i_owe ?? [], owed_to_me: r.owed_to_me ?? [] }))
      .catch((err) => setError(errorText(err)));
  }, [status]);
  useEffect(load, [load]);

  const change = async (id: string, next: Commitment["status"]) => {
    setError(null);
    try {
      await api.updateCommitment(id, { status: next });
      load();
    } catch (err) {
      setError(errorText(err));
    }
  };

  const column = (title: string, items: Commitment[], empty: string) => (
    <Card title={`${title} (${items.length})`}>
      {items.length === 0 ? (
        <p className="text-sm text-slate-500">{empty}</p>
      ) : (
        <ul className="divide-y divide-slate-200 dark:divide-slate-800">
          {items.map((c) => (
            <Row key={c.id} c={c} today={today} onChange={change} />
          ))}
        </ul>
      )}
    </Card>
  );

  return (
    <>
      <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Commitments</h1>
        <div className="flex rounded-lg border border-slate-300 p-0.5 text-sm dark:border-slate-700" role="tablist">
          {(["open", "done"] as const).map((s) => (
            <button
              key={s}
              role="tab"
              aria-selected={status === s}
              onClick={() => setStatus(s)}
              className={`rounded-md px-3 py-1 capitalize ${status === s ? "bg-brand-600 text-white" : "hover:bg-slate-100 dark:hover:bg-slate-900"}`}
            >
              {s}
            </button>
          ))}
        </div>
      </div>
      {error && (
        <div className="mb-4">
          <ErrorBox>{error}</ErrorBox>
        </div>
      )}
      {status === "open" && (
        <div className="mb-6">
          <Card title="Add a commitment">
            <AddForm onAdded={load} />
          </Card>
        </div>
      )}
      {lists === null ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          {column("I owe", lists.i_owe, status === "open" ? "Nothing you owe right now." : "Nothing completed yet.")}
          {column("Owed to me", lists.owed_to_me, status === "open" ? "Nobody owes you anything right now." : "Nothing completed yet.")}
        </div>
      )}
    </>
  );
}

export default function CommitmentsPage() {
  return (
    <>
      <Commitments />
    </>
  );
}
