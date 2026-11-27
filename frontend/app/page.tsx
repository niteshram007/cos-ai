"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Authed, Card, fmtTime, fmtWhen, useMe } from "@/components/Authed";
import { Markdown } from "@/components/Markdown";
import { Badge, ErrorBox, RISK_LABELS, btn } from "@/components/ui";
import {
  api,
  ApiError,
  errorText,
  type Brief,
  type CalendarEvent,
  type MailSummary,
  type SourceStatus,
  type TriageItem,
} from "@/lib/api";

function greeting(now: Date) {
  const h = now.getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

function EventRow({ e, now }: { e: CalendarEvent; now: number }) {
  const live = new Date(e.start).getTime() <= now && (!e.end || new Date(e.end).getTime() > now);
  const others = e.attendees.length;
  return (
    <li className={`flex gap-4 py-3 ${e.is_cancelled ? "opacity-50" : ""}`}>
      <div className="w-24 shrink-0 text-sm tabular-nums text-slate-500">
        {e.is_all_day ? "All day" : `${fmtTime(e.start)}${e.end ? `–${fmtTime(e.end)}` : ""}`}
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          {live && <span className="h-2 w-2 rounded-full bg-emerald-500" aria-label="In progress" />}
          <Link
            href={`/meetings/${e.id}`}
            className={`truncate font-medium hover:underline ${e.is_cancelled ? "line-through" : ""}`}
          >
            {e.subject ?? "(no title)"}
          </Link>
        </div>
        <div className="mt-0.5 text-xs text-slate-500">
          {[e.location, others ? `${others} attendee${others > 1 ? "s" : ""}` : null, e.response === "notResponded" ? "Not responded" : null]
            .filter(Boolean)
            .join(" · ")}
        </div>
      </div>
      {e.join_url && !e.is_cancelled && (
        <a
          href={e.join_url}
          target="_blank"
          rel="noreferrer"
          className="self-center rounded-md border border-slate-300 px-2 py-1 text-xs hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
        >
          Join
        </a>
      )}
    </li>
  );
}

function MailRow({ m }: { m: MailSummary }) {
  return (
    <li className="py-3">
      <a href={m.web_link ?? undefined} target="_blank" rel="noreferrer" className="block hover:opacity-80">
        <div className="flex items-center gap-2">
          {m.is_read === false && <span className="h-2 w-2 shrink-0 rounded-full bg-brand-600" aria-label="Unread" />}
          <span className={`truncate text-sm ${m.is_read === false ? "font-semibold" : ""}`}>
            {m.from ?? m.from_email ?? "Unknown sender"}
          </span>
          {m.importance === "high" && <span className="text-xs text-rose-600">!</span>}
          <span className="ml-auto shrink-0 text-xs text-slate-500">{fmtWhen(m.received)}</span>
        </div>
        <div className="truncate text-sm">{m.subject ?? "(no subject)"}</div>
        {m.preview && <div className="truncate text-xs text-slate-500">{m.preview}</div>}
      </a>
    </li>
  );
}

function BriefCard() {
  const [brief, setBrief] = useState<Brief | null | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.latestBrief().then((r) => setBrief(r.brief)).catch(() => setBrief(null));
  }, []);

  const generate = async () => {
    setBusy(true);
    setError(null);
    try {
      setBrief((await api.generateBrief()).brief);
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 503
          ? "The AI service isn't configured on the server, so the brief can't be generated."
          : errorText(err, "Couldn't generate the brief. Please try again."),
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card
      title={brief ? `Daily brief · ${new Date(brief.date + "T00:00").toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" })}` : "Daily brief"}
      action={
        <button onClick={generate} disabled={busy} className={btn}>
          {busy ? "Generating…" : brief ? "Refresh" : "Generate now"}
        </button>
      }
    >
      {error && <ErrorBox>{error}</ErrorBox>}
      {brief === undefined ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : brief ? (
        <Markdown text={brief.content} citations={brief.citations} />
      ) : (
        !error && <p className="text-sm text-slate-500">No brief yet. It is generated each morning, or generate one now.</p>
      )}
    </Card>
  );
}

function TriageRow({ t, onDone }: { t: TriageItem; onDone: (id: string) => void }) {
  return (
    <li className="flex gap-3 py-3">
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="truncate text-sm font-medium">{t.from ?? "Unknown"}</span>
          <Badge tone={t.score >= 70 ? "bad" : t.score >= 50 ? "warn" : "neutral"}>{t.score}</Badge>
          <span className="ml-auto shrink-0 text-xs text-slate-500">{fmtWhen(t.received)}</span>
        </div>
        <a href={t.web_link ?? undefined} target="_blank" rel="noreferrer" className="block truncate text-sm hover:underline">
          {t.subject ?? "(no subject)"}
        </a>
        {t.summary && <div className="text-xs text-slate-500">{t.summary}</div>}
        {t.risk_flags.length > 0 && (
          <div className="mt-1 flex flex-wrap gap-1">
            {t.risk_flags.map((f) => (
              <Badge key={f} tone="bad">
                ⚠ {RISK_LABELS[f] ?? f}
              </Badge>
            ))}
          </div>
        )}
      </div>
      <button onClick={() => onDone(t.id)} className={`${btn} self-start`} aria-label={`Mark ${t.subject ?? "item"} done`}>
        Done
      </button>
    </li>
  );
}

function TriageCard() {
  const [items, setItems] = useState<{ needs: TriageItem[]; important: TriageItem[] } | null>(null);

  useEffect(() => {
    api
      .triage()
      .then((r) => setItems({ needs: r.needs_reply, important: r.important }))
      .catch(() => setItems({ needs: [], important: [] }));
  }, []);

  const done = async (id: string) => {
    setItems((s) => s && { needs: s.needs.filter((x) => x.id !== id), important: s.important.filter((x) => x.id !== id) });
    await api.markHandled(id).catch(() => undefined);
  };

  return (
    <Card title="Needs your attention">
      {items === null ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : items.needs.length + items.important.length === 0 ? (
        <p className="text-sm text-slate-500">Nothing waiting on you.</p>
      ) : (
        <>
          {items.needs.length > 0 && (
            <>
              <h3 className="text-xs font-semibold tracking-wide text-slate-500 uppercase">Needs your reply</h3>
              <ul className="mb-3 divide-y divide-slate-200 dark:divide-slate-800">
                {items.needs.slice(0, 8).map((t) => (
                  <TriageRow key={t.id} t={t} onDone={done} />
                ))}
              </ul>
            </>
          )}
          {items.important.length > 0 && (
            <>
              <h3 className="text-xs font-semibold tracking-wide text-slate-500 uppercase">Important</h3>
              <ul className="divide-y divide-slate-200 dark:divide-slate-800">
                {items.important.slice(0, 6).map((t) => (
                  <TriageRow key={t.id} t={t} onDone={done} />
                ))}
              </ul>
            </>
          )}
        </>
      )}
    </Card>
  );
}

function Today() {
  const me = useMe();
  const [events, setEvents] = useState<CalendarEvent[] | null>(null);
  const [mail, setMail] = useState<MailSummary[] | null>(null);
  const [sources, setSources] = useState<Record<string, SourceStatus> | null>(null);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(t);
  }, []);

  useEffect(() => {
    api.calendarDay().then((r) => setEvents(r.events)).catch(() => setEvents([]));
    api.recentMail(8).then((r) => setMail(r.messages)).catch(() => setMail([]));
    api.sources().then((r) => setSources(r.sources)).catch(() => setSources(null));
  }, []);

  const firstName = (me.display_name ?? me.email).split(" ")[0];
  const notConnected = sources && !sources.mail.connected && !sources.calendar.connected;
  const syncing = sources && (!sources.mail.backfill_complete || !sources.calendar.backfill_complete);

  return (
    <>
      <h1 className="text-2xl font-semibold">
        {greeting(new Date())}, {firstName}
      </h1>
      <p className="mt-1 text-sm text-slate-500">
        {new Date().toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" })}
      </p>

      {notConnected && (
        <div className="mt-6 rounded-xl border border-brand-100 bg-brand-50 p-4 text-sm dark:border-slate-800 dark:bg-slate-900">
          Connect Outlook mail and calendar to get started.{" "}
          <Link href="/settings" className="font-medium text-brand-700 underline dark:text-brand-100">
            Go to Settings
          </Link>
        </div>
      )}
      {!notConnected && syncing && (
        <p className="mt-4 text-xs text-amber-700">Initial sync in progress — results will fill in shortly.</p>
      )}

      <div className="mt-6 grid grid-cols-1 gap-6">
        <BriefCard />
      </div>

      <div className="mt-6 grid grid-cols-1 gap-6 lg:grid-cols-2">
        <TriageCard />
        <Card
          title="Today's meetings"
          action={
            <Link href="/meetings" className="text-xs text-brand-700 hover:underline dark:text-brand-100">
              All meetings →
            </Link>
          }
        >
          {events === null ? (
            <p className="text-sm text-slate-500">Loading…</p>
          ) : events.length === 0 ? (
            <p className="text-sm text-slate-500">No meetings today.</p>
          ) : (
            <ul className="divide-y divide-slate-200 dark:divide-slate-800">
              {events.map((e) => (
                <EventRow key={e.id} e={e} now={now} />
              ))}
            </ul>
          )}
        </Card>
        <Card
          title="Inbox"
          action={
            <Link href="/ask" className="text-xs text-brand-700 hover:underline dark:text-brand-100">
              Ask about your inbox →
            </Link>
          }
        >
          {mail === null ? (
            <p className="text-sm text-slate-500">Loading…</p>
          ) : mail.length === 0 ? (
            <p className="text-sm text-slate-500">No messages yet.</p>
          ) : (
            <ul className="divide-y divide-slate-200 dark:divide-slate-800">
              {mail.map((m) => (
                <MailRow key={m.id} m={m} />
              ))}
            </ul>
          )}
        </Card>
      </div>
    </>
  );
}

export default function TodayPage() {
  return (
    <Authed>
      <Today />
    </Authed>
  );
}
