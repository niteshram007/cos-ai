"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Authed, fmtTime } from "@/components/Authed";
import { Badge } from "@/components/ui";
import { api, type MeetingSummary } from "@/lib/api";

const TRANSCRIPT_LABEL: Record<string, string> = {
  available: "Transcript",
  pending: "Transcript pending",
  none: "No transcript",
  error: "Transcript error",
  not_online: "Not a Teams meeting",
};

function dayLabel(iso: string) {
  return new Date(iso).toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" });
}

function Meetings() {
  const [when, setWhen] = useState<"upcoming" | "past">("upcoming");
  const [meetings, setMeetings] = useState<MeetingSummary[] | null>(null);

  useEffect(() => {
    let live = true;
    api
      .meetings(when, 14)
      .then((r) => live && setMeetings(r.meetings))
      .catch(() => live && setMeetings([]));
    return () => {
      live = false;
    };
  }, [when]);

  const groups: [string, MeetingSummary[]][] = [];
  for (const m of meetings ?? []) {
    const label = dayLabel(m.start);
    const last = groups[groups.length - 1];
    if (last && last[0] === label) last[1].push(m);
    else groups.push([label, [m]]);
  }

  return (
    <>
      <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Meetings</h1>
        <div className="flex rounded-lg border border-slate-300 p-0.5 text-sm dark:border-slate-700" role="tablist">
          {(["upcoming", "past"] as const).map((w) => (
            <button
              key={w}
              role="tab"
              aria-selected={when === w}
              onClick={() => {
                setMeetings(null);
                setWhen(w);
              }}
              className={`rounded-md px-3 py-1 capitalize ${when === w ? "bg-brand-600 text-white" : "hover:bg-slate-100 dark:hover:bg-slate-900"}`}
            >
              {w}
            </button>
          ))}
        </div>
      </div>
      {meetings === null ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : meetings.length === 0 ? (
        <p className="text-sm text-slate-500">No {when} meetings in the next two weeks.</p>
      ) : (
        <div className="space-y-6">
          {groups.map(([label, items]) => (
            <section key={label}>
              <h2 className="mb-2 text-sm font-semibold text-slate-500">{label}</h2>
              <ul className="divide-y divide-slate-200 rounded-xl border border-slate-200 bg-white dark:divide-slate-800 dark:border-slate-800 dark:bg-slate-900">
                {items.map((m) => (
                  <li key={m.id}>
                    <Link
                      href={`/meetings/${m.id}`}
                      className={`flex flex-col gap-1 px-4 py-3 hover:bg-slate-50 sm:flex-row sm:items-center sm:gap-4 dark:hover:bg-slate-800 ${m.is_cancelled ? "opacity-50" : ""}`}
                    >
                      <span className="w-28 shrink-0 text-sm text-slate-500 tabular-nums">
                        {fmtTime(m.start)}
                        {m.end ? `–${fmtTime(m.end)}` : ""}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className={`block truncate font-medium ${m.is_cancelled ? "line-through" : ""}`}>
                          {m.subject ?? "(no title)"}
                        </span>
                        <span className="block truncate text-xs text-slate-500">
                          {m.attendees.map((a) => a.name ?? a.email).filter(Boolean).slice(0, 5).join(", ")}
                        </span>
                      </span>
                      <span className="flex flex-wrap gap-1">
                        {m.has_prep && <Badge tone="info">Prep</Badge>}
                        {m.has_digest && <Badge tone="good">Digest</Badge>}
                        {when === "past" && m.transcript_status && (
                          <Badge tone={m.transcript_status === "available" ? "good" : "neutral"}>
                            {TRANSCRIPT_LABEL[m.transcript_status] ?? m.transcript_status}
                          </Badge>
                        )}
                      </span>
                    </Link>
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}
    </>
  );
}

export default function MeetingsPage() {
  return (
    <Authed>
      <Meetings />
    </Authed>
  );
}
