"use client";

import Link from "next/link";
import { useState } from "react";
import { ErrorBox, btn, btnPrimary, input } from "@cos/ui";
import { api, ApiError, errorText, type Commitment } from "@cos/api-client";
import { IconCheck, IconChevronLeft, IconEdit, IconMeetings, IconRefresh, IconSend, IconX } from "@/components/icons";
import { Avatar, DirectionTag } from "./List";
import {
  daysUntil,
  fmtDate,
  fmtDateTime,
  isOverdue,
  ORIGIN_LABEL,
  SOURCE_LABEL,
  STATUS_LABEL,
} from "../_lib/format";

/** The shared input style, sized to its content (the date picker). */
const inputAuto = input.replace("w-full", "w-auto");

function StatusPill({ c, today }: { c: Commitment; today: string }) {
  const overdue = isOverdue(c, today);
  const cls =
    c.status === "done"
      ? "bg-emerald-50 text-emerald-700 ring-emerald-200"
      : c.status === "dismissed"
        ? "bg-slate-50 text-slate-600 ring-slate-200"
        : overdue
          ? "bg-rose-50 text-rose-700 ring-rose-200"
          : "bg-brand-50 text-brand-700 ring-brand-200";
  const dot = c.status === "done" ? "bg-emerald-500" : c.status === "dismissed" ? "bg-slate-400" : overdue ? "bg-rose-500" : "bg-brand-500";
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11.5px] font-medium ring-1 ring-inset ${cls}`}>
      <span aria-hidden="true" className={`h-1.5 w-1.5 rounded-full ${dot}`} />
      {overdue ? "Overdue" : STATUS_LABEL[c.status]}
    </span>
  );
}

/** One fact in the summary strip under the title. */
function Fact({ label, children, sub, tone = "text-slate-900" }: { label: string; children: React.ReactNode; sub?: React.ReactNode; tone?: string }) {
  return (
    <div className="min-w-0 px-4 py-3">
      <div className="text-[11.5px] font-medium tracking-wide text-slate-500 uppercase">{label}</div>
      <div className={`mt-1 truncate text-[14px] font-medium ${tone}`}>{children}</div>
      {sub && <div className="mt-0.5 truncate text-[12px] text-slate-500">{sub}</div>}
    </div>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-1 gap-1 py-3 sm:grid-cols-[8rem_minmax(0,1fr)] sm:gap-4">
      <dt className="text-[13px] text-slate-500">{label}</dt>
      <dd className="min-w-0 text-[13.5px] text-slate-800">{children}</dd>
    </div>
  );
}

function SourceField({ c }: { c: Commitment }) {
  if (c.meeting) {
    return (
      <Link
        href={`/app/meetings/${encodeURIComponent(c.meeting.id)}`}
        className="group inline-flex max-w-full items-center gap-2 rounded-lg border border-line px-2.5 py-1.5 transition hover:border-brand-300 hover:bg-brand-50/50"
      >
        <IconMeetings className="h-4 w-4 shrink-0 text-slate-400 group-hover:text-brand-600" />
        <span className="min-w-0 truncate text-brand-700">
          {c.meeting.subject || "Meeting"}
          {c.meeting.starts_at ? <span className="text-slate-500">, {fmtDate(c.meeting.starts_at)}</span> : null}
        </span>
      </Link>
    );
  }
  if (c.source) {
    const kind = SOURCE_LABEL[c.source.source] ?? "Item";
    return (
      <div>
        <div className="text-slate-800">
          <span className="text-slate-500">{kind}:</span> {c.source.subject || "(no subject)"}
          {c.source.occurred_at ? <span className="text-slate-500">, {fmtDate(c.source.occurred_at)}</span> : null}
        </div>
        {c.source.web_link && (
          <a href={c.source.web_link} target="_blank" rel="noreferrer" className="text-[13px] text-brand-700 hover:underline">
            Open original
          </a>
        )}
      </div>
    );
  }
  return <span className="text-slate-500">None</span>;
}

function dueSummary(c: Commitment, today: string): { text: string; sub: string | null; tone: string } {
  if (!c.due_date) return { text: "No due date", sub: null, tone: "text-slate-500" };
  const n = daysUntil(c.due_date, today);
  const date = fmtDate(c.due_date);
  if (c.status !== "open") return { text: date, sub: null, tone: "text-slate-700" };
  if (n < 0) return { text: date, sub: n === -1 ? "1 day overdue" : `${-n} days overdue`, tone: "text-rose-700" };
  if (n === 0) return { text: "Today", sub: date, tone: "text-amber-700" };
  if (n === 1) return { text: "Tomorrow", sub: date, tone: "text-amber-700" };
  return { text: date, sub: `In ${n} days`, tone: "text-slate-900" };
}

export function Detail({
  c,
  today,
  onChanged,
  onBack,
}: {
  c: Commitment;
  today: string;
  onChanged: () => void;
  onBack: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(c.description);
  const [due, setDue] = useState(c.due_date ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const patch = async (body: Parameters<typeof api.updateCommitment>[1]) => {
    setBusy(true);
    setError(null);
    try {
      await api.updateCommitment(c.id, body);
      onChanged();
      return true;
    } catch (e) {
      setError(errorText(e));
      return false;
    } finally {
      setBusy(false);
    }
  };

  const saveText = async () => {
    const t = text.trim();
    if (!t || t === c.description) {
      setEditing(false);
      setText(c.description);
      return;
    }
    if (await patch({ description: t })) setEditing(false);
  };

  const saveDue = async (value: string) => {
    setDue(value);
    if ((value || null) === (c.due_date ?? null)) return;
    await patch({ due_date: value || null });
  };

  const remind = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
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
      setNotice(`A reminder to ${r.to.join(", ")} is waiting in Approvals.`);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const open = c.status === "open";
  const dueNow = dueSummary(c, today);
  return (
    <div className="animate-fade-in overflow-hidden rounded-xl border border-line bg-white shadow-sm">
      <div className="px-5 pt-4 pb-5 sm:px-6">
        <button type="button" onClick={onBack} className="mb-3 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-900 lg:hidden">
          <IconChevronLeft className="h-4 w-4" /> All commitments
        </button>

        <div className="flex flex-wrap items-center gap-2">
          <StatusPill c={c} today={today} />
          <DirectionTag c={c} />
          {c.user_edited && <span className="text-[12px] text-slate-400">Edited by you</span>}
        </div>

        {editing ? (
          <div className="mt-3">
            <textarea
              aria-label="Description"
              value={text}
              onChange={(e) => setText(e.target.value)}
              maxLength={1000}
              rows={3}
              className={input}
              autoFocus
            />
            <div className="mt-2 flex gap-2">
              <button type="button" className={btnPrimary} onClick={() => void saveText()} disabled={busy || !text.trim()}>
                Save
              </button>
              <button
                type="button"
                className={btn}
                onClick={() => {
                  setEditing(false);
                  setText(c.description);
                }}
                disabled={busy}
              >
                Cancel
              </button>
            </div>
          </div>
        ) : (
          <div className="mt-3 flex items-start gap-3">
            <h2
              className={`min-w-0 flex-1 text-[19px] leading-snug font-semibold tracking-tight break-words ${open ? "text-slate-900" : "text-slate-600"}`}
            >
              {c.description}
            </h2>
            <button
              type="button"
              className="shrink-0 rounded-lg p-1.5 text-slate-500 transition hover:bg-slate-100 hover:text-slate-900"
              onClick={() => setEditing(true)}
              aria-label="Edit description"
              title="Edit description"
            >
              <IconEdit className="h-4 w-4" />
            </button>
          </div>
        )}

        <div className="mt-4 flex flex-wrap gap-2">
          {open ? (
            <>
              <button type="button" className={`${btnPrimary} inline-flex items-center gap-1.5`} onClick={() => void patch({ status: "done" })} disabled={busy}>
                <IconCheck className="h-4 w-4" />
                Mark done
              </button>
              {c.direction === "owed_to_me" && (
                <button
                  type="button"
                  className={`${btn} inline-flex items-center gap-1.5`}
                  onClick={() => void remind()}
                  disabled={busy}
                  title="Prepares a short reminder email; it is sent only after you approve it"
                >
                  <IconSend className="h-4 w-4 text-slate-500" />
                  Send reminder
                </button>
              )}
              <button
                type="button"
                className={`${btn} inline-flex items-center gap-1.5`}
                onClick={() => void patch({ status: "dismissed" })}
                disabled={busy}
                title="Not a real commitment"
              >
                <IconX className="h-4 w-4 text-slate-500" />
                Dismiss
              </button>
            </>
          ) : (
            <button type="button" className={`${btn} inline-flex items-center gap-1.5`} onClick={() => void patch({ status: "open" })} disabled={busy}>
              <IconRefresh className="h-4 w-4 text-slate-500" />
              Reopen
            </button>
          )}
        </div>
        {notice && (
          <p role="status" className="mt-3 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-[13px] text-emerald-800">
            {notice}{" "}
            <Link href="/app/approvals" className="font-medium text-emerald-900 underline-offset-2 hover:underline">
              Open Approvals
            </Link>
          </p>
        )}
        {error && (
          <div className="mt-3">
            <ErrorBox>{error}</ErrorBox>
          </div>
        )}
      </div>

      <div className="grid grid-cols-1 divide-y divide-line border-y border-line bg-slate-50/60 sm:grid-cols-3 sm:divide-x sm:divide-y-0">
        <div className="flex min-w-0 items-center gap-3 px-4 py-3">
          <Avatar c={{ ...c, status: "open" }} size="h-9 w-9 text-[12px]" />
          <div className="min-w-0">
            <div className="text-[11.5px] font-medium tracking-wide text-slate-500 uppercase">{c.direction === "i_owe" ? "Owed to" : "Owed by"}</div>
            <div className="mt-0.5 truncate text-[14px] font-medium text-slate-900">{c.counterparty ?? <span className="text-slate-500">Not known</span>}</div>
            {c.counterparty_email && <div className="truncate text-[12px] text-slate-500">{c.counterparty_email}</div>}
          </div>
        </div>
        <Fact label="Due" sub={dueNow.sub} tone={dueNow.tone}>
          {dueNow.text}
        </Fact>
        <Fact label="Origin" sub={c.origin !== "manual" && c.confidence != null ? `${Math.round(c.confidence * 100)}% confidence` : null}>
          {ORIGIN_LABEL[c.origin] ?? c.origin}
        </Fact>
      </div>

      <div className="px-5 pb-2 sm:px-6">
        <dl className="divide-y divide-line">
          <Field label="Due date">
            <div className="flex flex-wrap items-center gap-2">
              <input
                aria-label="Due date"
                type="date"
                value={due}
                onChange={(e) => setDue(e.target.value)}
                onBlur={(e) => void saveDue(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") void saveDue(e.currentTarget.value);
                }}
                disabled={busy}
                className={`${inputAuto} py-1.5`}
              />
              {due && (
                <button type="button" className="text-[13px] text-slate-500 hover:text-slate-900" onClick={() => void saveDue("")} disabled={busy}>
                  Clear
                </button>
              )}
            </div>
          </Field>
          <Field label="Source">
            <SourceField c={c} />
          </Field>
          <Field label="Activity">
            <ul className="space-y-1 text-[13px]">
              <li>
                <span className="text-slate-500">Created</span> {fmtDateTime(c.created_at)}
              </li>
              {c.updated_at && c.updated_at !== c.created_at && (
                <li>
                  <span className="text-slate-500">Updated</span> {fmtDateTime(c.updated_at)}
                </li>
              )}
              {c.completed_at && (
                <li>
                  <span className="text-slate-500">Completed</span> {fmtDateTime(c.completed_at)}
                </li>
              )}
            </ul>
          </Field>
        </dl>
      </div>
    </div>
  );
}

export function AddForm({ onAdded, onCancel }: { onAdded: (id: string) => void; onCancel: () => void }) {
  const [direction, setDirection] = useState<Commitment["direction"]>("i_owe");
  const [description, setDescription] = useState("");
  const [who, setWho] = useState("");
  const [due, setDue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <form
      className="animate-fade-in overflow-hidden rounded-xl border border-line bg-white shadow-sm"
      onSubmit={async (e) => {
        e.preventDefault();
        if (!description.trim()) return;
        setError(null);
        setBusy(true);
        try {
          const r = await api.createCommitment({
            direction,
            description: description.trim(),
            counterparty_name: who.trim() || null,
            due_date: due || null,
          });
          onAdded(r.id);
        } catch (err) {
          setError(errorText(err));
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="border-b border-line px-5 py-4 sm:px-6">
        <h2 className="text-[15px] font-semibold tracking-tight text-slate-900">New commitment</h2>
        <p className="mt-0.5 text-[13px] text-slate-500">Something you promised, or something someone promised you.</p>
      </div>
      <div className="grid grid-cols-1 gap-4 px-5 py-5 sm:grid-cols-2 sm:px-6">
        <label className="text-[13px] font-medium text-slate-700 sm:col-span-2">
          What
          <textarea
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            maxLength={1000}
            rows={2}
            placeholder="Send the revised pricing"
            className={`${input} mt-1.5 font-normal`}
            autoFocus
          />
        </label>
        <fieldset className="sm:col-span-2">
          <legend className="text-[13px] font-medium text-slate-700">Direction</legend>
          <div className="mt-1.5 inline-flex rounded-lg bg-slate-100 p-0.5 text-[13px]">
            {(
              [
                ["i_owe", "I owe"],
                ["owed_to_me", "Owed to me"],
              ] as const
            ).map(([value, label]) => (
              <label
                key={value}
                className={`cursor-pointer rounded-md px-3 py-1 transition has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-brand-500 ${
                  direction === value ? "bg-white font-medium text-slate-900 shadow-sm" : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <input
                  type="radio"
                  name="direction"
                  value={value}
                  checked={direction === value}
                  onChange={() => setDirection(value)}
                  className="sr-only"
                />
                {label}
              </label>
            ))}
          </div>
        </fieldset>
        <label className="text-[13px] font-medium text-slate-700">
          {direction === "i_owe" ? "Owed to" : "Owed by"}
          <input value={who} onChange={(e) => setWho(e.target.value)} maxLength={256} placeholder="Name" className={`${input} mt-1.5 font-normal`} />
        </label>
        <label className="text-[13px] font-medium text-slate-700">
          Due date
          <input type="date" value={due} onChange={(e) => setDue(e.target.value)} className={`${input} mt-1.5 font-normal`} />
        </label>
      </div>
      {error && (
        <div className="px-5 pb-3 sm:px-6">
          <ErrorBox>{error}</ErrorBox>
        </div>
      )}
      <div className="flex justify-end gap-2 border-t border-line bg-slate-50/60 px-5 py-3 sm:px-6">
        <button type="button" className={btn} onClick={onCancel} disabled={busy}>
          Cancel
        </button>
        <button type="submit" className={btnPrimary} disabled={busy || !description.trim()}>
          Add commitment
        </button>
      </div>
    </form>
  );
}
