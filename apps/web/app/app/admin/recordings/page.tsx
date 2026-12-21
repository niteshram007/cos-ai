"use client";

import { useCallback, useEffect, useState } from "react";
import { api, errorText, type AdminRecording } from "@cos/api-client";
import { Badge, ErrorBox, btn, fmtAgo } from "@cos/ui";

const STATUS: Record<string, [string, "good" | "warn" | "bad" | "info" | "neutral"]> = {
  recording: ["recording", "info"],
  uploaded: ["waiting to transcribe", "info"],
  transcribing: ["transcribing", "info"],
  transcribed: ["done", "good"],
  failed: ["failed", "bad"],
  deleted: ["deleted", "neutral"],
};
const ACCURATE: Record<string, string> = {
  pending: "accurate pass running",
  done: "accurate",
  failed: "accurate pass failed",
  skipped: "fast only",
};

const minutes = (s: number | null) => (s === null ? "–" : s < 60 ? `${s} s` : `${Math.round(s / 60)} min`);

export default function RecordingsPage() {
  const [state, setState] = useState<"attention" | "recent">("attention");
  const [rows, setRows] = useState<AdminRecording[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .adminRecordings(state)
      .then((r) => {
        setRows(r.recordings);
        setError(null);
      })
      .catch((err) => setError(errorText(err, "Could not load recordings.")));
  }, [state]);
  useEffect(load, [load]);

  const retry = async (r: AdminRecording) => {
    setBusy(r.id);
    setNotice(null);
    try {
      await api.adminRetryRecording(r.id);
      setNotice(`Transcribing ${r.owner}'s recording again.`);
      load();
    } catch (err) {
      setError(errorText(err, "Could not retry."));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Recordings</h1>
          <p className="mt-1 text-sm text-slate-600">
            Transcription status across the organisation. Titles and content stay private to their owners.
          </p>
        </div>
        <div role="group" aria-label="Show" className="flex overflow-hidden rounded-md border border-line-strong text-sm">
          {(
            [
              ["attention", "Needs attention"],
              ["recent", "Latest 50"],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              aria-pressed={state === key}
              onClick={() => {
                setRows(null);
                setState(key);
              }}
              className={`px-3 py-1.5 ${state === key ? "bg-slate-900 text-white" : "bg-white text-slate-700 hover:bg-slate-50"}`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      {notice && (
        <div role="status" className="rounded-md bg-emerald-50 p-3 text-sm text-emerald-800">
          {notice}
        </div>
      )}
      <div className="overflow-x-auto rounded-lg border border-line bg-white">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-line bg-slate-50 text-[12px] text-slate-500">
            <tr>
              <th className="px-4 py-2 font-medium">Owner</th>
              <th className="px-4 py-2 font-medium">Status</th>
              <th className="px-4 py-2 font-medium">Length</th>
              <th className="px-4 py-2 font-medium">Started</th>
              <th className="px-4 py-2 font-medium">Problem</th>
              <th className="px-4 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {!rows && !error && (
              <tr>
                <td colSpan={6} className="px-4 py-6 text-slate-500">
                  Loading…
                </td>
              </tr>
            )}
            {rows?.length === 0 && (
              <tr>
                <td colSpan={6} className="px-4 py-6 text-slate-500">
                  {state === "attention" ? "Nothing needs attention." : "No recordings yet."}
                </td>
              </tr>
            )}
            {rows?.map((r) => {
              const [label, tone] = STATUS[r.status] ?? [r.status, "neutral"];
              return (
                <tr key={r.id}>
                  <td className="px-4 py-2.5">
                    {r.owner}
                    <div className="text-[12px] text-slate-500">{r.origin === "upload" ? "uploaded file" : r.origin}</div>
                  </td>
                  <td className="px-4 py-2.5">
                    <Badge tone={tone}>{label}</Badge>
                    {r.accurate_pass && ACCURATE[r.accurate_pass] && (
                      <div className="mt-0.5 text-[12px] text-slate-500">{ACCURATE[r.accurate_pass]}</div>
                    )}
                  </td>
                  <td className="px-4 py-2.5 tabular-nums">{minutes(r.duration_seconds)}</td>
                  <td className="px-4 py-2.5 text-xs">{fmtAgo(r.created_at)}</td>
                  <td className="max-w-xs px-4 py-2.5 text-xs break-words text-slate-600">
                    {r.error ?? (r.status === "failed" && !r.has_audio ? "Audio is gone; it can't be retried." : "")}
                  </td>
                  <td className="px-4 py-2.5 text-right">
                    {r.can_retry && (
                      <button disabled={busy === r.id} onClick={() => void retry(r)} className={`${btn} px-2 py-0.5 text-xs`}>
                        Retry
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
