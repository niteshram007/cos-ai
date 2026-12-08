"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Card } from "@/components/Authed";
import { Badge, ErrorBox } from "@cos/ui";
import { api, errorText, type SharedReport } from "@cos/api-client";

/** A read-only meeting report a colleague shared: digest and, if included, the transcript. */
export default function SharedReportPage() {
  const { id } = useParams<{ id: string }>();
  const [r, setR] = useState<SharedReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api
      .sharedReport(id)
      .then(setR)
      .catch((e) => setError(errorText(e)));
  }, [id]);
  if (error) return <ErrorBox>{error}</ErrorBox>;
  if (!r) return <p className="text-sm text-slate-500">Loading…</p>;
  const d = r.digest;
  return (
    <>
      <Link href="/app/shared" className="text-sm text-slate-500 hover:underline">← Shared with me</Link>
      <h1 className="mt-2 text-2xl font-semibold">{r.subject ?? "(no title)"}</h1>
      <p className="mb-6 text-sm text-slate-500">
        {new Date(r.start).toLocaleString([], { dateStyle: "full", timeStyle: "short" })} · shared by {r.owner}
      </p>
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <Card title="Notes">
            {!d ? (
              <p className="text-sm text-slate-500">The notes are not ready yet.</p>
            ) : (
              <div className="space-y-4 text-sm">
                <p>{d.summary}</p>
                {d.decisions.length > 0 && (
                  <div>
                    <h3 className="mb-1 font-medium">Decisions</h3>
                    <ul className="list-disc space-y-1 pl-5">
                      {d.decisions.map((x, i) => (
                        <li key={i}>{x.description}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {d.action_items.length > 0 && (
                  <div>
                    <h3 className="mb-1 font-medium">Action items</h3>
                    <ul className="space-y-1">
                      {d.action_items.map((a, i) => (
                        <li key={i} className="flex flex-wrap items-center gap-2">
                          <Badge tone="neutral">{a.owner_name ?? "Someone"}</Badge>
                          <span>{a.description}</span>
                          {a.due_date && <span className="text-xs text-slate-500">due {a.due_date}</span>}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {(d.chapters?.length ?? 0) > 0 && (
                  <div>
                    <h3 className="mb-1 font-medium">Chapters</h3>
                    <ol className="space-y-0.5">
                      {d.chapters?.map((c, i) => (
                        <li key={i} className="flex gap-2">
                          <span className="w-12 shrink-0 font-mono text-xs leading-5 text-slate-500">{c.start}</span>
                          {c.title}
                        </li>
                      ))}
                    </ol>
                  </div>
                )}
                {d.open_questions.length > 0 && (
                  <div>
                    <h3 className="mb-1 font-medium">Open questions</h3>
                    <ul className="list-disc space-y-1 pl-5">
                      {d.open_questions.map((q, i) => (
                        <li key={i}>{q}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </Card>
          {r.transcripts.map((t) => (
            <Card key={t.id} title="Transcript">
              <pre className="max-h-[32rem] overflow-y-auto rounded-md bg-slate-50 p-3 text-sm whitespace-pre-wrap dark:bg-slate-950">{t.text}</pre>
            </Card>
          ))}
        </div>
        <div>
          <Card title={`Attendees (${r.attendees.length})`}>
            <ul className="space-y-1 text-sm">
              {r.attendees.map((a, i) => (
                <li key={i} className="truncate">{a ?? "?"}</li>
              ))}
            </ul>
          </Card>
        </div>
      </div>
    </>
  );
}
