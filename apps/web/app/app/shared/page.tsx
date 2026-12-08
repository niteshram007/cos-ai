"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Badge, ErrorBox } from "@cos/ui";
import { api, errorText, type SharedReportSummary } from "@cos/api-client";

/** Meeting notes colleagues shared with you (only meetings you attended). */
export default function SharedPage() {
  const [items, setItems] = useState<SharedReportSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api
      .sharedWithMe()
      .then((r) => setItems(r.shared))
      .catch((e) => {
        setError(errorText(e));
        setItems([]);
      });
  }, []);
  return (
    <>
      <h1 className="mb-1 text-2xl font-semibold">Shared with me</h1>
      <p className="mb-6 text-sm text-slate-500">Notes from meetings you attended, shared by the colleague who recorded them.</p>
      {error && <ErrorBox>{error}</ErrorBox>}
      {items === null ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : items.length === 0 ? (
        <p className="text-sm text-slate-500">Nothing has been shared with you yet.</p>
      ) : (
        <ul className="divide-y divide-slate-200 rounded-xl border border-slate-200 bg-white dark:divide-slate-800 dark:border-slate-800 dark:bg-slate-900">
          {items.map((s) => (
            <li key={s.id}>
              <Link href={`/app/shared/${s.id}`} className="flex flex-col gap-1 px-4 py-3 hover:bg-slate-50 sm:flex-row sm:items-center sm:gap-4 dark:hover:bg-slate-800">
                <span className="w-40 shrink-0 text-sm text-slate-500 tabular-nums">{new Date(s.start).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}</span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium">{s.subject ?? "(no title)"}</span>
                  <span className="block truncate text-xs text-slate-500">Shared by {s.owner}</span>
                </span>
                <span className="flex gap-1">
                  {s.has_digest ? <Badge tone="good">Notes</Badge> : <Badge tone="neutral">Notes pending</Badge>}
                  {s.include_transcript && <Badge tone="info">Transcript</Badge>}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
