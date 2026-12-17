"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Card } from "@/components/Authed";
import { Badge, ErrorBox } from "@cos/ui";
import { api, ApiError, errorText, type SharedReport } from "@cos/api-client";
import { IconChevronLeft } from "@/components/icons";
import { DigestBody, Transcript } from "../../_components/sections";
import { durationLabel, longDate, timeRange } from "../../_lib/time";

/** Notes from a meeting a colleague recorded and shared with you (you attended it): the summary,
 * decisions and action items, and the transcript if they included it. Read-only. */
export default function SharedMeetingPage() {
  const { id } = useParams<{ id: string }>();
  const [r, setR] = useState<SharedReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api
      .sharedReport(id)
      .then(setR)
      .catch((e) =>
        setError(e instanceof ApiError && e.status === 404 ? "These notes aren't shared with you, or sharing has stopped." : errorText(e)),
      );
  }, [id]);

  const back = (
    <Link href="/app/meetings" className="inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-800">
      <IconChevronLeft className="h-4 w-4" />
      Meetings
    </Link>
  );
  if (error)
    return (
      <>
        {back}
        <div className="mt-3">
          <ErrorBox>{error}</ErrorBox>
        </div>
      </>
    );
  if (!r) return <p className="text-sm text-slate-500">Loading…</p>;

  const start = new Date(r.start);
  const end = r.end ? new Date(r.end) : null;
  return (
    <>
      {back}
      <header className="mt-3 mb-5 border-b border-line pb-5">
        <h1 className="text-2xl font-semibold tracking-tight break-words text-slate-900">{r.subject ?? "(no title)"}</h1>
        <p className="mt-1 text-sm text-slate-600">
          {longDate(start)}
          {end ? ` · ${timeRange(start, end)} (${durationLabel(start, end)})` : ""}
        </p>
        <div className="mt-2 flex flex-wrap gap-1.5">
          <Badge tone="neutral">Shared by {r.owner}</Badge>
          <Badge tone="neutral">Read-only</Badge>
        </div>
      </header>
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="min-w-0 space-y-6 lg:col-span-2">
          <Card title="Meeting notes">
            {r.digest ? <DigestBody d={r.digest} mine={false} /> : <p className="text-sm text-slate-500">The notes are not ready yet.</p>}
          </Card>
          {r.transcripts.map((t) => (
            <Card key={t.id} title="Transcript">
              <Transcript text={t.text} />
            </Card>
          ))}
        </div>
        <aside>
          <Card title={`People (${r.attendees.length})`}>
            <ul className="space-y-1.5 text-sm">
              {r.attendees.map((a, i) => (
                <li key={i} className="truncate text-slate-800">
                  {a ?? "Unknown"}
                </li>
              ))}
            </ul>
          </Card>
        </aside>
      </div>
    </>
  );
}
