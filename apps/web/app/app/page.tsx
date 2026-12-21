"use client";

/** Today: the start page (2026-12-21). The day from Microsoft 365 in one place: the brief,
 *  the schedule, emails waiting for a reply, commitments due and the inbox.
 *
 *  It stays live without a reload: new mail or meetings (the `today.changed` live event) and
 *  a new brief (`notification`) refresh it within seconds; it also refreshes every 5 minutes
 *  and when the tab comes back into view. The brief itself is rewritten on the server every
 *  4 hours through the working day. A failed refresh keeps the last data on screen and says so.
 *
 *  Old chat links (`/app?c=…`, `/app?doc=…`) are forwarded to the chat at /app/chat. */

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  ApiError,
  errorText,
  type Brief,
  type CalendarEvent,
  type Commitment,
  type MailSummary,
  type SourceName,
  type SourceStatus,
  type TriageItem,
} from "@cos/api-client";
import { Markdown, RISK_LABELS, fmtTime, fmtWhen } from "@cos/ui";
import { useMe } from "@/components/Authed";
import { useLiveEvents } from "@/components/LiveEvents";
import { IconCheck, IconChevronRight, IconRefresh } from "@/components/icons";

const REFRESH_MS = 5 * 60_000;
const BRIEF_EVERY_MS = 4 * 60 * 60_000;
const BRIEF_UNTIL_HOUR = 20;

type Data = {
  brief: Brief | null;
  events: CalendarEvent[];
  needsReply: TriageItem[];
  important: TriageItem[];
  mail: MailSummary[];
  commitments: Commitment[];
  sources: Record<SourceName, SourceStatus> | null;
  headline: string | null;
};

const EMPTY: Data = { brief: null, events: [], needsReply: [], important: [], mail: [], commitments: [], sources: null, headline: null };

function greeting(now: Date) {
  const h = now.getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

function since(ms: number): string {
  const min = Math.floor(ms / 60_000);
  if (min < 1) return "just now";
  if (min < 60) return `${min} min ago`;
  const h = Math.floor(min / 60);
  return `${h} h ${min % 60} min ago`;
}

function until(ms: number): string {
  const min = Math.max(0, Math.round(ms / 60_000));
  if (min < 1) return "now";
  if (min < 60) return `in ${min} min`;
  return `in ${Math.floor(min / 60)} h ${min % 60 ? `${min % 60} min` : ""}`.trim();
}

const localDay = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

/** Load everything at once; each part fails on its own, and a failed part keeps its last value. */
function useToday() {
  const [data, setData] = useState<Data | null>(null);
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);
  const [failed, setFailed] = useState(false);
  const [loading, setLoading] = useState(false);
  const last = useRef<Data>(EMPTY);
  const running = useRef(false);

  const load = useCallback(async () => {
    if (running.current) return;
    running.current = true;
    setLoading(true);
    const [brief, cal, triage, mail, commitments, sources, home] = await Promise.allSettled([
      api.latestBrief(),
      api.calendarDay(),
      api.triage(3),
      api.recentMail(6),
      api.commitments("open"),
      api.sources(),
      api.chatHome(),
    ]);
    const prev = last.current;
    const next: Data = {
      brief: brief.status === "fulfilled" ? brief.value.brief : prev.brief,
      events: cal.status === "fulfilled" ? cal.value.events : prev.events,
      needsReply: triage.status === "fulfilled" ? triage.value.needs_reply : prev.needsReply,
      important: triage.status === "fulfilled" ? triage.value.important : prev.important,
      mail: mail.status === "fulfilled" ? mail.value.messages : prev.mail,
      commitments: commitments.status === "fulfilled" ? [...commitments.value.i_owe, ...commitments.value.owed_to_me] : prev.commitments,
      sources: sources.status === "fulfilled" ? sources.value.sources : prev.sources,
      headline: home.status === "fulfilled" ? home.value.headline : prev.headline,
    };
    last.current = next;
    setData(next);
    const all = [brief, cal, triage, mail, commitments, sources];
    const anyFailed = all.some((r) => r.status === "rejected");
    setFailed(anyFailed);
    if (!all.every((r) => r.status === "rejected")) setUpdatedAt(Date.now());
    setLoading(false);
    running.current = false;
  }, []);

  // First load, the 5-minute refresh, and a refresh when the tab comes back into view.
  useEffect(() => {
    load();
    const timer = setInterval(load, REFRESH_MS);
    const onVisible = () => {
      if (document.visibilityState === "visible") load();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [load]);

  // Live: new mail/meetings or a new brief; a burst of changes becomes one refresh.
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null);
  useLiveEvents((e) => {
    if (e.type === "today.changed" || (e.type === "notification" && e.data.kind === "brief_ready")) {
      if (pending.current) clearTimeout(pending.current);
      pending.current = setTimeout(load, 2_000);
    }
  });
  useEffect(() => () => {
    if (pending.current) clearTimeout(pending.current);
  }, []);

  const patch = useCallback((fn: (d: Data) => Data) => {
    setData((d) => {
      if (!d) return d;
      const next = fn(d);
      last.current = next;
      return next;
    });
  }, []);

  return { data, updatedAt, failed, loading, load, patch };
}

function useNow(stepMs = 30_000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), stepMs);
    return () => clearInterval(t);
  }, [stepMs]);
  return now;
}

// --- Pieces ----------------------------------------------------------------------------------

function Section({ title, count, action, children }: { title: string; count?: number; action?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="min-w-0 overflow-hidden rounded-lg border border-line bg-white">
      <header className="flex items-center gap-2 border-b border-line px-4 py-2.5">
        <h2 className="text-[13.5px] font-semibold text-slate-800">{title}</h2>
        {count !== undefined && count > 0 && <span className="text-[12.5px] tabular-nums text-slate-500">{count}</span>}
        <div className="ml-auto">{action}</div>
      </header>
      {children}
    </section>
  );
}

function Quiet({ children }: { children: React.ReactNode }) {
  return <p className="px-4 py-5 text-[13.5px] text-slate-500">{children}</p>;
}

function LiveStatus({ updatedAt, failed, loading, onRefresh, now }: { updatedAt: number | null; failed: boolean; loading: boolean; onRefresh: () => void; now: number }) {
  return (
    <div className="flex items-center gap-2 text-[12.5px] text-slate-500" role="status" aria-live="polite">
      <span className={`h-1.5 w-1.5 rounded-full ${failed ? "bg-amber-500" : "bg-emerald-500"}`} aria-hidden="true" />
      <span>
        {failed
          ? updatedAt
            ? `Couldn't refresh everything; showing data from ${fmtTime(new Date(updatedAt).toISOString())}`
            : "Couldn't load your day"
          : updatedAt
            ? `Live · updated ${since(now - updatedAt)}`
            : "Loading…"}
      </span>
      <button
        onClick={onRefresh}
        disabled={loading}
        aria-label="Refresh now"
        title="Refresh now"
        className="flex h-7 w-7 items-center justify-center rounded-md text-slate-500 transition hover:bg-black/[0.05] hover:text-slate-800 disabled:opacity-50"
      >
        <IconRefresh className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
      </button>
    </div>
  );
}

function BriefSection({ brief, onUpdated, now }: { brief: Brief | null; onUpdated: (b: Brief) => void; now: number }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const today = localDay(new Date(now));
  // The server re-checks every 4 hours until 20:00 and rewrites the brief only when the
  // day has changed, so the written time can be older than 4 hours.
  const next = brief ? Date.parse(brief.created_at) + BRIEF_EVERY_MS : null;
  const nextLabel =
    !brief || brief.date !== today || new Date(now).getHours() >= BRIEF_UNTIL_HOUR
      ? "next brief tomorrow morning"
      : next && next > now && new Date(next).getHours() < BRIEF_UNTIL_HOUR
        ? `next check around ${fmtTime(new Date(next).toISOString())}`
        : "checked every 4 hours; rewritten when something changes";

  const update = async () => {
    setBusy(true);
    setError(null);
    try {
      onUpdated((await api.generateBrief()).brief);
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 503
          ? "The AI service isn't set up on the server, so the brief can't be written."
          : errorText(err, "Couldn't update the brief. Try again in a moment."),
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section
      title="Brief"
      action={
        <button onClick={update} disabled={busy} className="rounded-md px-2 py-1 text-[12.5px] font-medium text-brand-700 transition hover:bg-brand-50 disabled:opacity-50">
          {busy ? "Updating…" : brief ? "Update now" : "Write it now"}
        </button>
      }
    >
      <div className="px-4 py-3">
        {error && (
          <p role="alert" className="mb-2 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-[13px] text-rose-800">
            {error}
          </p>
        )}
        {brief ? (
          <>
            {brief.date !== today && (
              <p className="mb-2 text-[12.5px] text-amber-700">
                This is {new Date(brief.date + "T00:00").toLocaleDateString([], { weekday: "long" })}&rsquo;s brief. Today&rsquo;s is written at your brief time.
              </p>
            )}
            <div className="text-[14px] leading-relaxed [overflow-wrap:anywhere] text-slate-800">
              <Markdown text={brief.content} citations={brief.citations} />
            </div>
            <p className="mt-3 text-[12px] text-slate-400">
              Written {fmtTime(brief.created_at)} · {nextLabel}
            </p>
          </>
        ) : (
          !error && <p className="text-[13.5px] text-slate-500">No brief yet. It&rsquo;s written each morning and updated every 4 hours during the day.</p>
        )}
      </div>
    </Section>
  );
}

function Schedule({ events, now }: { events: CalendarEvent[]; now: number }) {
  const shown = events.filter((e) => !e.is_cancelled);
  const timed = shown.filter((e) => !e.is_all_day);
  const allDay = shown.filter((e) => e.is_all_day);
  const nextIdx = timed.findIndex((e) => Date.parse(e.end ?? e.start) > now);
  const next = nextIdx >= 0 ? timed[nextIdx] : null;
  const live = next && Date.parse(next.start) <= now;
  const left = timed.filter((e) => Date.parse(e.start) > now).length;

  return (
    <Section
      title="Schedule"
      count={shown.length}
      action={
        <Link href="/app/meetings" className="text-[12.5px] text-slate-500 hover:text-slate-800">
          All meetings
        </Link>
      }
    >
      {next && (
        <div className="border-b border-line bg-slate-50/70 px-4 py-2.5 text-[13px]">
          <span className={`font-medium ${live ? "text-emerald-700" : "text-slate-800"}`}>{live ? "Now" : `Next ${until(Date.parse(next.start) - now)}`}</span>
          <span className="text-slate-600"> · {next.subject ?? "(no title)"}</span>
          {left > 0 && <span className="text-slate-400"> · {left} still to come</span>}
        </div>
      )}
      {!next && timed.length > 0 && <div className="border-b border-line bg-slate-50/70 px-4 py-2.5 text-[13px] text-slate-600">No more meetings today.</div>}
      {shown.length === 0 ? (
        <Quiet>No meetings today.</Quiet>
      ) : (
        <ol className="divide-y divide-line">
          {allDay.map((e) => (
            <li key={e.id} className="flex items-center gap-3 px-4 py-2.5">
              <span className="w-[92px] shrink-0 text-[12.5px] text-slate-500">All day</span>
              <Link href={`/app/meetings/${e.id}`} className="min-w-0 truncate text-[13.5px] text-slate-800 hover:underline">
                {e.subject ?? "(no title)"}
              </Link>
            </li>
          ))}
          {timed.map((e, i) => {
            const end = Date.parse(e.end ?? e.start);
            const past = end <= now;
            const current = Date.parse(e.start) <= now && end > now;
            const clash = i > 0 && Date.parse(e.start) < Date.parse(timed[i - 1].end ?? timed[i - 1].start);
            return (
              <li key={e.id} className={`flex items-center gap-3 px-4 py-2.5 ${past ? "opacity-55" : ""} ${current ? "bg-emerald-50/50" : ""}`}>
                <span className="w-[92px] shrink-0 text-[12.5px] tabular-nums text-slate-500">
                  {fmtTime(e.start)}
                  {e.end ? `–${fmtTime(e.end)}` : ""}
                </span>
                <span className="min-w-0 flex-1">
                  <Link href={`/app/meetings/${e.id}`} className="block truncate text-[13.5px] text-slate-800 hover:underline">
                    {e.subject ?? "(no title)"}
                  </Link>
                  <span className="block truncate text-[12px] text-slate-500">
                    {[
                      current ? "In progress" : null,
                      clash ? "Overlaps the meeting before" : null,
                      e.response === "notResponded" ? "You haven't replied" : null,
                      e.location,
                      e.attendees.length ? `${e.attendees.length} people` : null,
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </span>
                </span>
                {e.join_url && !past && (
                  <a
                    href={e.join_url}
                    target="_blank"
                    rel="noreferrer"
                    className={`shrink-0 rounded-md border px-2.5 py-1 text-[12.5px] font-medium transition ${
                      current ? "border-emerald-600 bg-emerald-600 text-white hover:bg-emerald-700" : "border-line-strong text-slate-700 hover:bg-slate-50"
                    }`}
                  >
                    Join
                  </a>
                )}
              </li>
            );
          })}
        </ol>
      )}
    </Section>
  );
}

function Replies({ items, important, onDone }: { items: TriageItem[]; important: TriageItem[]; onDone: (id: string) => void }) {
  const rows = [...items.map((t) => ({ t, reply: true })), ...important.filter((x) => !items.some((y) => y.id === x.id)).map((t) => ({ t, reply: false }))].slice(0, 8);
  return (
    <Section title="Waiting on you" count={items.length}>
      {rows.length === 0 ? (
        <Quiet>Nothing is waiting on you.</Quiet>
      ) : (
        <ul className="divide-y divide-line">
          {rows.map(({ t, reply }) => (
            <li key={t.id} className="flex items-start gap-3 px-4 py-2.5">
              <div className="min-w-0 flex-1">
                <div className="flex items-baseline gap-2">
                  <span className="truncate text-[13.5px] font-medium text-slate-800">{t.from ?? "Unknown sender"}</span>
                  <span className={`shrink-0 text-[11.5px] ${reply ? "text-brand-700" : "text-slate-500"}`}>{reply ? "Reply needed" : "Important"}</span>
                  <span className="ml-auto shrink-0 text-[12px] text-slate-400">{fmtWhen(t.received)}</span>
                </div>
                <a href={t.web_link ?? undefined} target="_blank" rel="noreferrer" className="block truncate text-[13px] text-slate-700 hover:underline">
                  {t.subject ?? "(no subject)"}
                </a>
                {t.summary && <p className="mt-0.5 line-clamp-2 text-[12.5px] text-slate-500">{t.summary}</p>}
                {t.risk_flags.length > 0 && (
                  <p className="mt-1 text-[12px] font-medium text-rose-700">Check carefully: {t.risk_flags.map((f) => RISK_LABELS[f] ?? f).join(", ")}</p>
                )}
              </div>
              <button
                onClick={() => onDone(t.id)}
                aria-label={`Mark "${t.subject ?? "this email"}" as handled`}
                title="Handled"
                className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-line text-slate-500 transition hover:border-line-strong hover:text-slate-800"
              >
                <IconCheck className="h-3.5 w-3.5" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

function CommitmentsDue({ items, now, onDone }: { items: Commitment[]; now: number; onDone: (id: string) => void }) {
  const today = localDay(new Date(now));
  const week = localDay(new Date(now + 7 * 86_400_000));
  const due = items
    .filter((c) => c.due_date && c.due_date <= week)
    .sort((a, b) => (a.due_date ?? "").localeCompare(b.due_date ?? ""))
    .slice(0, 7);
  const label = (d: string) =>
    d < today ? "Overdue" : d === today ? "Today" : new Date(d + "T00:00").toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
  return (
    <Section
      title="Commitments due"
      count={due.length}
      action={
        <Link href="/app/commitments" className="text-[12.5px] text-slate-500 hover:text-slate-800">
          All commitments
        </Link>
      }
    >
      {due.length === 0 ? (
        <Quiet>Nothing due in the next 7 days.</Quiet>
      ) : (
        <ul className="divide-y divide-line">
          {due.map((c) => {
            const d = c.due_date as string;
            return (
              <li key={c.id} className="flex items-start gap-3 px-4 py-2.5">
                <span className={`w-[68px] shrink-0 pt-px text-[12px] font-medium ${d < today ? "text-rose-700" : d === today ? "text-amber-700" : "text-slate-500"}`}>{label(d)}</span>
                <span className="min-w-0 flex-1">
                  <Link href={`/app/commitments?id=${c.id}`} className="block text-[13.5px] text-slate-800 hover:underline">
                    {c.description}
                  </Link>
                  <span className="text-[12px] text-slate-500">
                    {c.direction === "i_owe" ? `You owe${c.counterparty ? ` ${c.counterparty}` : ""}` : `${c.counterparty ?? "Someone"} owes you`}
                  </span>
                </span>
                {c.direction === "i_owe" && (
                  <button
                    onClick={() => onDone(c.id)}
                    aria-label={`Mark "${c.description}" done`}
                    title="Done"
                    className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-line text-slate-500 transition hover:border-line-strong hover:text-slate-800"
                  >
                    <IconCheck className="h-3.5 w-3.5" />
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </Section>
  );
}

function Inbox({ mail }: { mail: MailSummary[] }) {
  return (
    <Section title="Inbox">
      {mail.length === 0 ? (
        <Quiet>No recent messages.</Quiet>
      ) : (
        <ul className="divide-y divide-line">
          {mail.map((m) => (
            <li key={m.id}>
              <a href={m.web_link ?? undefined} target="_blank" rel="noreferrer" className="block px-4 py-2.5 transition hover:bg-slate-50">
                <span className="flex items-baseline gap-2">
                  {m.is_read === false && <span className="h-1.5 w-1.5 shrink-0 translate-y-[-1px] rounded-full bg-brand-600" aria-label="Unread" />}
                  <span className={`truncate text-[13.5px] ${m.is_read === false ? "font-semibold text-slate-900" : "text-slate-700"}`}>{m.from ?? m.from_email ?? "Unknown sender"}</span>
                  {m.importance === "high" && <span className="shrink-0 text-[11.5px] font-medium text-rose-700">High importance</span>}
                  <span className="ml-auto shrink-0 text-[12px] text-slate-400">{fmtWhen(m.received)}</span>
                </span>
                <span className="block truncate text-[13px] text-slate-700">{m.subject ?? "(no subject)"}</span>
              </a>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

function Skeleton() {
  return (
    <div className="mt-6 grid grid-cols-1 gap-5 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]" aria-hidden="true">
      {[0, 1].map((col) => (
        <div key={col} className="space-y-5">
          {[0, 1].map((k) => (
            <div key={k} className="h-48 animate-pulse rounded-lg border border-line bg-slate-50" />
          ))}
        </div>
      ))}
    </div>
  );
}

// --- Page ------------------------------------------------------------------------------------

export default function TodayPage() {
  const router = useRouter();
  const me = useMe();
  const now = useNow();

  // Links from before chat moved to /app/chat.
  useEffect(() => {
    const q = new URLSearchParams(window.location.search);
    if (q.get("c") || q.get("doc")) router.replace(`/app/chat?${q.toString()}`);
  }, [router]);

  const { data, updatedAt, failed, loading, load, patch } = useToday();
  const firstName = (me.display_name ?? me.email).split(/[\s@]/)[0];
  const notConnected = useMemo(() => !!data?.sources && !data.sources.mail.connected && !data.sources.calendar.connected, [data]);
  const syncing = !!data?.sources && (!data.sources.mail.backfill_complete || !data.sources.calendar.backfill_complete);

  const handled = async (id: string) => {
    patch((d) => ({ ...d, needsReply: d.needsReply.filter((x) => x.id !== id), important: d.important.filter((x) => x.id !== id) }));
    await api.markHandled(id).catch(() => load());
  };
  const done = async (id: string) => {
    patch((d) => ({ ...d, commitments: d.commitments.filter((c) => c.id !== id) }));
    await api.updateCommitment(id, { status: "done" }).catch(() => load());
  };

  return (
    <div className="pt-2">
      <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-2">
        <div>
          <h1 className="text-[24px] font-semibold tracking-tight text-slate-900">
            {greeting(new Date(now))}, {firstName}
          </h1>
          <p className="mt-0.5 text-[13.5px] text-slate-500">{new Date(now).toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" })}</p>
        </div>
        <div className="flex items-center gap-3">
          <LiveStatus updatedAt={updatedAt} failed={failed} loading={loading} onRefresh={load} now={now} />
          <Link href="/app/chat" className="flex items-center gap-1 rounded-md bg-slate-900 px-3 py-1.5 text-[13px] font-medium whitespace-nowrap text-white transition hover:bg-slate-700">
            Ask about your day
            <IconChevronRight className="h-3.5 w-3.5" />
          </Link>
        </div>
      </div>

      {data?.headline && <p className="mt-4 rounded-md border border-amber-200 bg-amber-50 px-3.5 py-2 text-[13.5px] text-amber-900">{data.headline}</p>}

      {notConnected && (
        <div className="mt-5 rounded-lg border border-line bg-white px-4 py-4 text-[14px] text-slate-700">
          Your Outlook mail and calendar aren&rsquo;t connected yet, so there&rsquo;s nothing to show here.{" "}
          <Link href="/app/settings" className="font-medium text-brand-700 hover:underline">
            Connect Microsoft 365 in Settings
          </Link>
        </div>
      )}
      {!notConnected && syncing && <p className="mt-4 text-[12.5px] text-slate-500">Your mail and calendar are still being brought in. This page fills in as they arrive.</p>}

      {!data ? (
        <Skeleton />
      ) : (
        <div className="mt-6 grid grid-cols-1 items-start gap-5 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
          <div className="min-w-0 space-y-5">
            <BriefSection brief={data.brief} now={now} onUpdated={(b) => patch((d) => ({ ...d, brief: b }))} />
            <Replies items={data.needsReply} important={data.important} onDone={handled} />
          </div>
          <div className="min-w-0 space-y-5">
            <Schedule events={data.events} now={now} />
            <CommitmentsDue items={data.commitments} now={now} onDone={done} />
            <Inbox mail={data.mail} />
          </div>
        </div>
      )}
    </div>
  );
}
