"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Badge, btn, btnPrimary } from "@cos/ui";
import { api, type MeetingDetail } from "@cos/api-client";
import { IconX } from "@/components/icons";
import { entryTitle, isCancelled, type Entry } from "../_lib/entries";
import { durationLabel, longDate, timeRange } from "../_lib/time";
import { invitationText, People, responseLabel, whereLabel } from "./sections";

const TRANSCRIPT: Record<string, string> = {
  available: "Transcript available",
  pending: "Transcript pending",
  error: "Transcript unavailable",
};

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[5.5rem_1fr] gap-2 text-sm">
      <dt className="text-slate-500">{label}</dt>
      <dd className="min-w-0 break-words text-slate-800">{children}</dd>
    </div>
  );
}

/** The meeting's details beside the calendar (like the Teams calendar peek), with a link to
 * the full meeting page. */
export function Peek({ entry, now, onClose }: { entry: Entry; now: Date; onClose: () => void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [detail, setDetail] = useState<{ id: string; d: MeetingDetail | null } | null>(null);
  const ownId = entry.kind === "own" ? entry.m.id : null;

  useEffect(() => {
    heading.current?.focus();
  }, [entry.key]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  // The agenda and notes come from the meeting itself (one request when the panel opens).
  useEffect(() => {
    if (!ownId) return;
    let live = true;
    api
      .meeting(ownId)
      .then((d) => live && setDetail({ id: ownId, d }))
      .catch(() => live && setDetail({ id: ownId, d: null }));
    return () => {
      live = false;
    };
  }, [ownId]);

  const d = detail && detail.id === ownId ? detail.d : null;
  const loading = ownId !== null && (!detail || detail.id !== ownId);
  const title = entryTitle(entry);
  const cancelled = isCancelled(entry);
  const upcoming = entry.end > now;

  return (
    <div className="fixed inset-0 z-40" role="dialog" aria-modal="true" aria-label={title}>
      <div className="absolute inset-0 animate-fade-in bg-black/15" onClick={onClose} />
      <aside className="absolute inset-y-0 right-0 flex w-full max-w-md animate-slide-in-right flex-col border-l border-line bg-white shadow-sm">
        <div className="flex items-start gap-3 border-b border-line px-5 py-4">
          <div className="min-w-0 flex-1">
            <h2 ref={heading} tabIndex={-1} className={`text-lg font-semibold break-words text-slate-900 focus:outline-none ${cancelled ? "line-through" : ""}`}>
              {title}
            </h2>
            <p className="mt-0.5 text-sm text-slate-600">
              {longDate(entry.start)}
              <br />
              {entry.allDay ? "All day" : `${timeRange(entry.start, entry.end)} (${durationLabel(entry.start, entry.end)})`}
            </p>
          </div>
          <button type="button" onClick={onClose} aria-label="Close" className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100">
            <IconX className="h-[18px] w-[18px]" />
          </button>
        </div>

        <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-5 py-4">
          {entry.kind === "shared" ? (
            <>
              <div className="flex flex-wrap gap-1.5">
                <Badge tone="neutral">Shared by {entry.s.owner}</Badge>
                {entry.s.has_digest ? <Badge tone="good">Notes ready</Badge> : <Badge tone="neutral">Notes pending</Badge>}
                {entry.s.include_transcript && <Badge tone="info">Transcript included</Badge>}
              </div>
              <p className="text-sm text-slate-600">
                {entry.s.owner} recorded this meeting and shared the notes with you
                {entry.s.include_transcript ? ", including the transcript" : ""}.
              </p>
            </>
          ) : (
            <>
              <div className="flex flex-wrap gap-1.5">
                {cancelled && <Badge tone="bad">Cancelled</Badge>}
                {entry.m.source === "adhoc_meeting" && <Badge tone="neutral">Recorded conversation</Badge>}
                {entry.m.response && responseLabel(entry.m.response) && entry.m.response !== "organizer" && (
                  <Badge tone="neutral">{responseLabel(entry.m.response)?.label}</Badge>
                )}
                {entry.m.has_prep && <Badge tone="info">Prep ready</Badge>}
                {entry.m.has_digest && <Badge tone="good">Notes ready</Badge>}
                {entry.m.transcript_status && TRANSCRIPT[entry.m.transcript_status] && (
                  <Badge tone={entry.m.transcript_status === "available" ? "good" : "neutral"}>{TRANSCRIPT[entry.m.transcript_status]}</Badge>
                )}
              </div>
              <dl className="space-y-2">
                {whereLabel(entry.m) && <Row label="Location">{whereLabel(entry.m)}</Row>}
                {entry.m.organizer && <Row label="Organizer">{entry.m.organizer.name ?? entry.m.organizer.email}</Row>}
              </dl>
              {entry.shares.length > 0 && (
                <div className="rounded-lg border border-line bg-slate-50 px-3 py-2 text-sm">
                  {entry.shares.map((s) => (
                    <p key={s.id}>
                      {s.owner} shared notes from this meeting.{" "}
                      <Link href={`/app/meetings/shared/${s.id}`} className="text-brand-700 hover:underline">
                        Read shared notes
                      </Link>
                    </p>
                  ))}
                </div>
              )}
              {d?.digest && (
                <section>
                  <h3 className="mb-1 text-sm font-semibold text-slate-900">Summary</h3>
                  <p className="line-clamp-6 text-sm leading-relaxed text-slate-700">{d.digest.summary}</p>
                  {d.digest.action_items.length > 0 && (
                    <p className="mt-1 text-xs text-slate-500">
                      {d.digest.action_items.length} action item{d.digest.action_items.length === 1 ? "" : "s"},{" "}
                      {d.digest.decisions.length} decision{d.digest.decisions.length === 1 ? "" : "s"}
                    </p>
                  )}
                </section>
              )}
              {d && invitationText(d.body) && (
                <section>
                  <h3 className="mb-1 text-sm font-semibold text-slate-900">Agenda</h3>
                  <p className="line-clamp-[10] text-sm whitespace-pre-wrap text-slate-700">{invitationText(d.body)}</p>
                </section>
              )}
              {loading && <p className="text-xs text-slate-400">Loading details…</p>}
              {entry.m.attendees.length > 0 && (
                <section>
                  <h3 className="mb-2 text-sm font-semibold text-slate-900">People ({entry.m.attendees.length})</h3>
                  <People attendees={entry.m.attendees} limit={8} />
                </section>
              )}
            </>
          )}
        </div>

        <div className="flex flex-wrap gap-2 border-t border-line px-5 py-3">
          {entry.kind === "shared" ? (
            <Link href={`/app/meetings/shared/${entry.s.id}`} className={btnPrimary}>
              Open shared notes
            </Link>
          ) : (
            <>
              <Link href={`/app/meetings/${entry.m.id}`} className={btnPrimary}>
                Open full details
              </Link>
              {entry.m.join_url && upcoming && !cancelled && (
                <a href={entry.m.join_url} target="_blank" rel="noreferrer" className={btn}>
                  Join
                </a>
              )}
              {entry.m.web_link && (
                <a href={entry.m.web_link} target="_blank" rel="noreferrer" className={btn}>
                  Open in Outlook
                </a>
              )}
            </>
          )}
        </div>
      </aside>
    </div>
  );
}
