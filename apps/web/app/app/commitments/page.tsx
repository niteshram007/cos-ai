"use client";

import Link from "next/link";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Badge, ErrorBox, btn, btnPrimary, dueTone, input, localToday } from "@cos/ui";
import { api, ApiError, errorText, type Commitment } from "@cos/api-client";
import { IconChevronLeft, IconCommitments, IconSearch } from "@/components/icons";

/* Commitments: a list on the left, the selected commitment's details on the right. The selection
   is in the URL (?id=) so a commitment can be linked to. */

type StatusFilter = "open" | "done" | "all";
type DirectionFilter = "all" | Commitment["direction"];
type SortKey = "overdue" | "due" | "counterparty";

const STATUS_TABS: { key: StatusFilter; label: string }[] = [
  { key: "open", label: "Open" },
  { key: "done", label: "Done" },
  { key: "all", label: "All" },
];

const STATUS_LABEL: Record<Commitment["status"], string> = { open: "Open", done: "Done", dismissed: "Dismissed" };

const ORIGIN_LABEL: Record<string, string> = {
  extracted: "Found in a message",
  meeting: "From a meeting",
  manual: "Added by you",
};

const SOURCE_LABEL: Record<string, string> = {
  mail: "Email",
  calendar: "Calendar event",
  transcript: "Meeting transcript",
  teams: "Teams message",
  chat: "Teams chat",
};

const fmtDate = (d: string) =>
  new Date(d.length === 10 ? `${d}T12:00:00` : d).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short", year: "numeric" });
const fmtDateTime = (iso: string) =>
  new Date(iso).toLocaleString([], { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });

function counterpartyLine(c: Commitment): string {
  if (c.direction === "i_owe") return c.counterparty ? `You owe ${c.counterparty}` : "You owe this";
  return c.counterparty ? `${c.counterparty} owes you` : "Owed to you";
}

function isOverdue(c: Commitment, today: string): boolean {
  return c.status === "open" && !!c.due_date && c.due_date < today;
}

function DueBadge({ c, today }: { c: Commitment; today: string }) {
  if (!c.due_date) return null;
  if (c.status !== "open") return <span>due {fmtDate(c.due_date)}</span>;
  const tone = dueTone(c.due_date, today);
  const label = c.due_date < today ? "Overdue" : c.due_date === today ? "Due today" : `Due ${fmtDate(c.due_date)}`;
  return <Badge tone={tone}>{c.due_date < today ? `${label} · ${fmtDate(c.due_date)}` : label}</Badge>;
}

function sortItems(items: Commitment[], key: SortKey, today: string): Commitment[] {
  const due = (c: Commitment) => c.due_date ?? "9999-12-31";
  const byDue = (a: Commitment, b: Commitment) => due(a).localeCompare(due(b)) || b.created_at.localeCompare(a.created_at);
  const out = [...items];
  if (key === "counterparty") {
    out.sort((a, b) => (a.counterparty ?? "￿").localeCompare(b.counterparty ?? "￿") || byDue(a, b));
  } else if (key === "due") {
    out.sort(byDue);
  } else {
    // Open before closed, overdue first, then by due date.
    const rank = (c: Commitment) => (c.status !== "open" ? 2 : isOverdue(c, today) ? 0 : 1);
    out.sort((a, b) => rank(a) - rank(b) || byDue(a, b));
  }
  return out;
}

function ListRow({ c, active, today, onSelect }: { c: Commitment; active: boolean; today: string; onSelect: (id: string) => void }) {
  return (
    <li>
      <button
        onClick={() => onSelect(c.id)}
        aria-current={active ? "true" : undefined}
        className={`w-full rounded-md border px-3.5 py-2.5 text-left transition ${active ? "border-line-strong bg-white shadow-sm" : "border-transparent hover:bg-black/[0.035]"}`}
      >
        <div className={`line-clamp-2 text-[14px] ${c.status === "open" ? "text-slate-900" : "text-slate-500"}`}>{c.description}</div>
        <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[12px] text-slate-500">
          <span className="truncate">{counterpartyLine(c)}</span>
          <DueBadge c={c} today={today} />
          {c.status !== "open" && <Badge tone={c.status === "done" ? "good" : "neutral"}>{STATUS_LABEL[c.status]}</Badge>}
        </div>
      </button>
    </li>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-1 gap-1 py-2.5 sm:grid-cols-[9rem_minmax(0,1fr)] sm:gap-4">
      <dt className="text-[13px] text-slate-500">{label}</dt>
      <dd className="min-w-0 text-[14px] text-slate-800">{children}</dd>
    </div>
  );
}

function SourceField({ c }: { c: Commitment }) {
  if (c.meeting) {
    return (
      <Link href={`/app/meetings/${encodeURIComponent(c.meeting.id)}`} className="text-brand-700 hover:underline">
        {c.meeting.subject || "Meeting"}
        {c.meeting.starts_at ? `, ${fmtDate(c.meeting.starts_at)}` : ""}
      </Link>
    );
  }
  if (c.source) {
    const kind = SOURCE_LABEL[c.source.source] ?? "Item";
    return (
      <div>
        <div className="text-slate-800">
          {kind}: {c.source.subject || "(no subject)"}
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

function Detail({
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
  return (
    <div className="animate-fade-in rounded-lg border border-line bg-white p-5 shadow-sm sm:p-6">
      <button onClick={onBack} className="mb-3 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-900 lg:hidden">
        <IconChevronLeft className="h-4 w-4" /> All commitments
      </button>

      <div className="flex flex-wrap items-center gap-2 text-[12.5px] text-slate-500">
        <Badge tone={c.status === "done" ? "good" : c.status === "dismissed" ? "neutral" : isOverdue(c, today) ? "bad" : "info"}>
          {isOverdue(c, today) ? "Overdue" : STATUS_LABEL[c.status]}
        </Badge>
        <span>{counterpartyLine(c)}</span>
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
            <button className={btnPrimary} onClick={() => void saveText()} disabled={busy || !text.trim()}>
              Save
            </button>
            <button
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
        <div className="mt-2 flex items-start gap-3">
          <h2 className="min-w-0 flex-1 text-lg font-semibold tracking-tight break-words text-slate-900">{c.description}</h2>
          <button className={`${btn} shrink-0`} onClick={() => setEditing(true)}>
            Edit
          </button>
        </div>
      )}

      <div className="mt-4 flex flex-wrap gap-2">
        {open ? (
          <>
            <button className={btnPrimary} onClick={() => void patch({ status: "done" })} disabled={busy}>
              Mark done
            </button>
            {c.direction === "owed_to_me" && (
              <button className={btn} onClick={() => void remind()} disabled={busy} title="Prepares a short reminder email; it is sent only after you approve it">
                Send reminder
              </button>
            )}
            <button className={btn} onClick={() => void patch({ status: "dismissed" })} disabled={busy} title="Not a real commitment">
              Dismiss
            </button>
          </>
        ) : (
          <button className={btn} onClick={() => void patch({ status: "open" })} disabled={busy}>
            Reopen
          </button>
        )}
      </div>
      {notice && (
        <p role="status" className="mt-3 text-[13px] text-slate-700">
          {notice}{" "}
          <Link href="/app/approvals" className="text-brand-700 hover:underline">
            Open Approvals
          </Link>
        </p>
      )}
      {error && (
        <div className="mt-3">
          <ErrorBox>{error}</ErrorBox>
        </div>
      )}

      <dl className="mt-5 divide-y divide-line border-t border-line">
        <Field label="Direction">{c.direction === "i_owe" ? "You owe this" : "Owed to you"}</Field>
        <Field label={c.direction === "i_owe" ? "Owed to" : "Owed by"}>
          {c.counterparty ?? <span className="text-slate-500">Not known</span>}
          {c.counterparty_email && <span className="ml-2 text-[13px] text-slate-500">{c.counterparty_email}</span>}
        </Field>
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
              className={`${input} w-auto py-1.5`}
            />
            {due && (
              <button className="text-[13px] text-slate-500 hover:text-slate-900" onClick={() => void saveDue("")} disabled={busy}>
                Clear
              </button>
            )}
          </div>
        </Field>
        <Field label="Origin">
          {ORIGIN_LABEL[c.origin] ?? c.origin}
          {c.origin !== "manual" && c.confidence != null && (
            <span className="ml-2 text-[13px] text-slate-500">{Math.round(c.confidence * 100)}% confidence</span>
          )}
        </Field>
        <Field label="Source">
          <SourceField c={c} />
        </Field>
        <Field label="Created">{fmtDateTime(c.created_at)}</Field>
        {c.updated_at && c.updated_at !== c.created_at && <Field label="Updated">{fmtDateTime(c.updated_at)}</Field>}
        {c.completed_at && <Field label="Completed">{fmtDateTime(c.completed_at)}</Field>}
      </dl>
    </div>
  );
}

function AddForm({ onAdded, onCancel }: { onAdded: (id: string) => void; onCancel: () => void }) {
  const [direction, setDirection] = useState<Commitment["direction"]>("i_owe");
  const [description, setDescription] = useState("");
  const [who, setWho] = useState("");
  const [due, setDue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <form
      className="rounded-lg border border-line bg-white p-5 shadow-sm sm:p-6"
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
      <h2 className="text-[15px] font-semibold tracking-tight text-slate-900">New commitment</h2>
      <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label className="text-[13px] text-slate-600 sm:col-span-2">
          What
          <textarea
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            maxLength={1000}
            rows={2}
            placeholder="Send the revised pricing"
            className={`${input} mt-1`}
            autoFocus
          />
        </label>
        <label className="text-[13px] text-slate-600">
          Direction
          <select value={direction} onChange={(e) => setDirection(e.target.value as Commitment["direction"])} className={`${input} mt-1`}>
            <option value="i_owe">I owe</option>
            <option value="owed_to_me">Owed to me</option>
          </select>
        </label>
        <label className="text-[13px] text-slate-600">
          {direction === "i_owe" ? "Owed to" : "Owed by"}
          <input value={who} onChange={(e) => setWho(e.target.value)} maxLength={256} placeholder="Name" className={`${input} mt-1`} />
        </label>
        <label className="text-[13px] text-slate-600">
          Due date
          <input type="date" value={due} onChange={(e) => setDue(e.target.value)} className={`${input} mt-1`} />
        </label>
      </div>
      {error && (
        <div className="mt-3">
          <ErrorBox>{error}</ErrorBox>
        </div>
      )}
      <div className="mt-4 flex gap-2">
        <button type="submit" className={btnPrimary} disabled={busy || !description.trim()}>
          Add
        </button>
        <button type="button" className={btn} onClick={onCancel} disabled={busy}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function CommitmentsView() {
  const router = useRouter();
  const params = useSearchParams();
  const selectedId = params.get("id");
  const today = localToday();

  const [status, setStatus] = useState<StatusFilter>("open");
  const [direction, setDirection] = useState<DirectionFilter>("all");
  const [sort, setSort] = useState<SortKey>("overdue");
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<Commitment[] | null>(null);
  const [extra, setExtra] = useState<Commitment | null>(null);
  const [missing, setMissing] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .commitments(status)
      .then((r) => {
        setItems([...(r.i_owe ?? []), ...(r.owed_to_me ?? [])]);
        setError(null);
      })
      .catch((e) => setError(errorText(e, "Could not load commitments.")));
  }, [status]);
  useEffect(load, [load]);

  const select = useCallback(
    (id: string | null) => {
      setAdding(false);
      router.replace(id ? `/app/commitments?id=${encodeURIComponent(id)}` : "/app/commitments", { scroll: false });
    },
    [router],
  );

  const fromList = items?.find((c) => c.id === selectedId) ?? null;
  const selected = fromList ?? (extra?.id === selectedId ? extra : null);

  // A linked commitment outside the current filter (or just changed status): fetch it on its own.
  const loadExtra = useCallback(() => {
    if (!selectedId) return;
    api
      .commitment(selectedId)
      .then((c) => {
        setExtra(c);
        setMissing(null);
      })
      .catch(() => setMissing(selectedId));
  }, [selectedId]);
  useEffect(() => {
    if (!items || !selectedId || fromList || extra?.id === selectedId || missing === selectedId) return;
    loadExtra();
  }, [items, selectedId, fromList, extra, missing, loadExtra]);

  const changed = () => {
    load();
    if (selectedId && !fromList) loadExtra();
    else if (selectedId) setExtra(null);
  };

  const visible = useMemo(() => {
    if (!items) return null;
    const q = query.trim().toLowerCase();
    const filtered = items.filter(
      (c) =>
        (direction === "all" || c.direction === direction) &&
        (!q ||
          c.description.toLowerCase().includes(q) ||
          (c.counterparty ?? "").toLowerCase().includes(q) ||
          (c.source?.subject ?? "").toLowerCase().includes(q) ||
          (c.meeting?.subject ?? "").toLowerCase().includes(q)),
    );
    return sortItems(filtered, sort, today);
  }, [items, direction, query, sort, today]);

  const overdue = items?.filter((c) => isOverdue(c, today)).length ?? 0;
  const filtering = direction !== "all" || query.trim() !== "";
  const showDetail = adding || !!selectedId;

  const emptyText =
    status === "open"
      ? "No open commitments. New ones are picked up from your email and meetings, or you can add one."
      : status === "done"
        ? "Nothing marked done yet."
        : "No commitments yet.";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Commitments</h1>
          <p className="mt-1 max-w-xl text-sm text-slate-500">What you have promised others and what others have promised you, from email, meetings and your own entries.</p>
        </div>
        <button
          className={btn}
          onClick={() => {
            setAdding(true);
            if (selectedId) router.replace("/app/commitments", { scroll: false });
          }}
        >
          New commitment
        </button>
      </div>

      {error && <ErrorBox>{error}</ErrorBox>}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,380px)_minmax(0,1fr)]">
        <nav aria-label="Commitments" className={`min-w-0 space-y-3 ${showDetail ? "hidden lg:block" : ""}`}>
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex rounded-lg border border-slate-200 bg-white p-0.5 text-sm" role="tablist" aria-label="Status">
              {STATUS_TABS.map((t) => (
                <button
                  key={t.key}
                  role="tab"
                  aria-selected={status === t.key}
                  onClick={() => setStatus(t.key)}
                  className={`rounded-md px-3 py-1 ${status === t.key ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100"}`}
                >
                  {t.label}
                </button>
              ))}
            </div>
            <select
              aria-label="Direction"
              value={direction}
              onChange={(e) => setDirection(e.target.value as DirectionFilter)}
              className={`${input} w-auto py-1.5`}
            >
              <option value="all">Both directions</option>
              <option value="i_owe">I owe</option>
              <option value="owed_to_me">Owed to me</option>
            </select>
          </div>
          <div className="flex gap-2">
            <label className="relative min-w-0 flex-1">
              <span className="sr-only">Search commitments</span>
              <IconSearch className="pointer-events-none absolute top-1/2 left-2.5 h-4 w-4 -translate-y-1/2 text-slate-400" />
              <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search" className={`${input} py-1.5 pl-8`} />
            </label>
            <select aria-label="Sort" value={sort} onChange={(e) => setSort(e.target.value as SortKey)} className={`${input} w-auto py-1.5`}>
              <option value="overdue">Overdue first</option>
              <option value="due">Due date</option>
              <option value="counterparty">Person</option>
            </select>
          </div>

          {visible === null ? (
            !error && <p className="px-1 text-sm text-slate-500">Loading…</p>
          ) : (
            <>
              <p className="px-1 text-[12px] text-slate-500">
                {visible.length} commitment{visible.length === 1 ? "" : "s"}
                {overdue > 0 && ` · ${overdue} overdue`}
              </p>
              {visible.length === 0 ? (
                <p className="px-1 text-sm text-slate-500">{filtering ? "Nothing matches these filters." : emptyText}</p>
              ) : (
                <ul className="space-y-1">
                  {visible.map((c) => (
                    <ListRow key={c.id} c={c} active={c.id === selectedId} today={today} onSelect={select} />
                  ))}
                </ul>
              )}
            </>
          )}
        </nav>

        <section aria-label="Commitment details" className={`min-w-0 lg:sticky lg:top-4 lg:self-start ${showDetail ? "" : "hidden lg:block"}`}>
          {adding ? (
            <AddForm
              onCancel={() => setAdding(false)}
              onAdded={(id) => {
                load();
                select(id);
              }}
            />
          ) : selected ? (
            <Detail key={selected.id} c={selected} today={today} onChanged={changed} onBack={() => select(null)} />
          ) : selectedId && missing === selectedId ? (
            <div className="rounded-lg border border-line bg-white p-6 text-sm text-slate-600">
              <button onClick={() => select(null)} className="mb-3 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-900 lg:hidden">
                <IconChevronLeft className="h-4 w-4" /> All commitments
              </button>
              <p>This commitment could not be found. It may have been removed.</p>
            </div>
          ) : selectedId ? (
            <p className="text-sm text-slate-500">Loading…</p>
          ) : (
            <div className="rounded-lg border border-dashed border-line-strong bg-white/60 p-10 text-center">
              <IconCommitments className="mx-auto h-6 w-6 text-slate-400" />
              <p className="mt-3 font-medium text-slate-800">Select a commitment</p>
              <p className="mt-1 text-sm text-slate-500">Its details, source and actions appear here.</p>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

export default function CommitmentsPage() {
  return (
    <Suspense fallback={<p className="text-sm text-slate-500">Loading…</p>}>
      <CommitmentsView />
    </Suspense>
  );
}
