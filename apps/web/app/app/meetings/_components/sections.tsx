"use client";

import { useEffect, useRef } from "react";
import { Badge } from "@cos/ui";
import type { MeetingAttendee, MeetingDigest, MeetingSummary } from "@cos/api-client";

// Read-only pieces shared by the calendar's side panel, the meeting page and shared notes.

/** Where the meeting happens: the room, "Microsoft Teams meeting", or both. */
export function whereLabel(m: Pick<MeetingSummary, "location" | "is_online">): string | null {
  const loc = m.location?.trim() || null;
  if (!m.is_online) return loc;
  if (!loc || /microsoft teams/i.test(loc)) return "Microsoft Teams meeting";
  return `${loc} · Microsoft Teams meeting`;
}

const RESPONSE: Record<string, { label: string; tone: string }> = {
  organizer: { label: "Organizer", tone: "text-slate-600" },
  accepted: { label: "Accepted", tone: "text-emerald-700" },
  tentativelyaccepted: { label: "Tentative", tone: "text-amber-700" },
  declined: { label: "Declined", tone: "text-rose-700" },
  none: { label: "No response", tone: "text-slate-500" },
  notresponded: { label: "No response", tone: "text-slate-500" },
};

export function responseLabel(response: string | null | undefined): { label: string; tone: string } | null {
  if (!response) return null;
  return RESPONSE[response.toLowerCase()] ?? { label: response, tone: "text-slate-500" };
}

function initials(name: string): string {
  const parts = name.replace(/[^\p{L}\s]/gu, " ").trim().split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "") + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase() || "?";
}

/** Organizer and attendees with their replies, as in the Teams/Outlook tracking list. */
export function People({ attendees, limit }: { attendees: MeetingAttendee[]; limit?: number }) {
  const counts = { accepted: 0, tentative: 0, declined: 0, none: 0 };
  for (const a of attendees) {
    if (a.is_organizer) continue;
    const r = (a.response ?? "none").toLowerCase();
    if (r === "accepted") counts.accepted++;
    else if (r === "tentativelyaccepted") counts.tentative++;
    else if (r === "declined") counts.declined++;
    else counts.none++;
  }
  const summary = [
    counts.accepted && `${counts.accepted} accepted`,
    counts.tentative && `${counts.tentative} tentative`,
    counts.declined && `${counts.declined} declined`,
    counts.none && `${counts.none} no response`,
  ].filter(Boolean);
  const shown = limit ? attendees.slice(0, limit) : attendees;
  return (
    <div>
      {summary.length > 0 && <p className="mb-2 text-xs text-slate-500">{summary.join(" · ")}</p>}
      <ul className="space-y-2">
        {shown.map((a, i) => {
          const name = a.name ?? a.email ?? "Unknown";
          const r = a.is_organizer ? RESPONSE.organizer : responseLabel(a.response);
          return (
            <li key={`${a.email ?? name}-${i}`} className="flex items-center gap-2.5 text-sm">
              <span
                aria-hidden="true"
                className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-slate-100 text-[11px] font-medium text-slate-600"
              >
                {initials(name)}
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-slate-800">{name}</span>
                {a.name && a.email && <span className="block truncate text-xs text-slate-500">{a.email}</span>}
              </span>
              {r && <span className={`shrink-0 text-xs ${r.tone}`}>{r.label}</span>}
            </li>
          );
        })}
      </ul>
      {limit && attendees.length > limit && (
        <p className="mt-2 text-xs text-slate-500">and {attendees.length - limit} more</p>
      )}
    </div>
  );
}

export function List({ items }: { items: string[] }) {
  return (
    <ul className="list-disc space-y-1 pl-5 text-sm">
      {items.map((x, i) => (
        <li key={i}>{x}</li>
      ))}
    </ul>
  );
}

const LINE = /^\[((?:\d+:)?\d{2}:\d{2})\] ([^:]{1,120}): (.*)$/;

function seconds(stamp: string): number {
  return stamp.split(":").reduce((total, part) => total * 60 + Number(part), 0);
}

/** Transcript lines ("[mm:ss] Speaker: text"). `focus` (seconds, from a citation link
 * /app/meetings/<id>#t=<seconds>) highlights and scrolls to the line said at that moment. */
export function Transcript({ text, focus }: { text: string; focus?: number | null }) {
  const lines = text.split("\n");
  let target = -1;
  if (focus != null) {
    lines.forEach((line, i) => {
      const m = LINE.exec(line);
      if (m && seconds(m[1]) <= focus) target = i;
    });
  }
  const focused = useRef<HTMLParagraphElement | null>(null);
  useEffect(() => {
    focused.current?.scrollIntoView({ block: "center" });
  }, [target]);
  return (
    <div className="max-h-[36rem] space-y-2 overflow-y-auto rounded-lg border border-line bg-slate-50 p-4 text-sm leading-relaxed">
      {lines.map((line, i) => {
        const m = LINE.exec(line);
        if (!m) return line.trim() ? <p key={i} className="whitespace-pre-wrap">{line}</p> : null;
        return (
          <p
            key={i}
            ref={i === target ? focused : undefined}
            className={i === target ? "-mx-1 rounded bg-amber-100 px-1" : undefined}
          >
            <span className="mr-2 font-mono text-xs text-slate-500 tabular-nums">{m[1]}</span>
            <span className="font-medium text-slate-900">{m[2]}:</span> {m[3]}
          </p>
        );
      })}
    </div>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div>
      <h3 className="mb-1.5 text-sm font-semibold text-slate-900">{title}</h3>
      {children}
    </div>
  );
}

/** The meeting digest without the follow-up email (summary, decisions, action items...).
 * `mine`: the viewer owns the meeting, so their own action items read "You". */
export function DigestBody({ d, mine }: { d: Omit<MeetingDigest, "follow_up_email">; mine: boolean }) {
  return (
    <div className="space-y-5 text-sm">
      <div className="space-y-2.5 leading-relaxed text-slate-700">
        {d.summary
          .split(/\n\s*\n/)
          .filter((p) => p.trim())
          .map((p, i) => (
            <p key={i}>{p.trim()}</p>
          ))}
      </div>
      {(d.notes?.length ?? 0) > 0 && (
        <Section title="Notes">
          <div className="space-y-3">
            {d.notes?.map((n, i) => (
              <div key={i}>
                <p className="flex items-baseline gap-2 font-medium text-slate-900">
                  {n.start && (
                    <a href={`#t=${seconds(n.start)}`} className="font-mono text-xs font-normal text-slate-500 tabular-nums hover:underline">
                      {n.start}
                    </a>
                  )}
                  <span>{n.topic}</span>
                </p>
                <ul className="mt-1 list-disc space-y-1 pl-5 text-slate-700">
                  {n.points.map((pt, j) => (
                    <li key={j}>{pt}</li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </Section>
      )}
      {d.decisions.length > 0 && (
        <Section title="Decisions">
          <ul className="list-disc space-y-1 pl-5">
            {d.decisions.map((x, i) => (
              <li key={i}>
                {x.description}
                {x.decided_by && <span className="text-slate-500"> ({x.decided_by})</span>}
              </li>
            ))}
          </ul>
        </Section>
      )}
      {d.action_items.length > 0 && (
        <Section title="Action items">
          <ul className="divide-y divide-line rounded-lg border border-line">
            {d.action_items.map((a, i) => (
              <li key={i} className="flex flex-wrap items-center gap-2 px-3 py-2">
                <span className="min-w-0 flex-1">{a.description}</span>
                {a.due_date && <span className="text-xs text-slate-500">Due {a.due_date}</span>}
                <Badge tone={mine && a.owner_is_ceo ? "info" : "neutral"}>
                  {mine && a.owner_is_ceo ? "You" : (a.owner_name ?? "Unassigned")}
                </Badge>
              </li>
            ))}
          </ul>
        </Section>
      )}
      {d.open_questions.length > 0 && (
        <Section title="Open questions">
          <List items={d.open_questions} />
        </Section>
      )}
      {(d.key_questions?.length ?? 0) > 0 && (
        <Section title="Key questions">
          <ul className="space-y-1.5">
            {d.key_questions?.map((q, i) => (
              <li key={i}>
                <span className="font-medium">{q.question}</span>{" "}
                {q.answered ? (
                  <span className="text-slate-600">{q.answer ?? "Answered"}</span>
                ) : (
                  <Badge tone="warn">Unanswered</Badge>
                )}
              </li>
            ))}
          </ul>
        </Section>
      )}
      {(d.chapters?.length ?? 0) > 0 && (
        <Section title="Chapters">
          <ol className="space-y-0.5">
            {d.chapters?.map((c, i) => (
              <li key={i} className="flex gap-3">
                <span className="w-12 shrink-0 font-mono text-xs leading-5 text-slate-500 tabular-nums">{c.start}</span>
                <span>{c.title}</span>
              </li>
            ))}
          </ol>
        </Section>
      )}
    </div>
  );
}

/** The invitation text (agenda) without the Teams join boilerplate. */
export function invitationText(body: string): string {
  const cut = body.search(/_{10,}|Microsoft Teams (?:meeting|Need help\?)|Join on your computer/i);
  return (cut >= 0 ? body.slice(0, cut) : body).replace(/\n{3,}/g, "\n\n").trim();
}
