"use client";

import { useEffect, useRef, useState } from "react";
import { Markdown } from "@cos/ui";
import { api, ApiError } from "@cos/api-client";
import { IconX } from "@/components/icons";

const MINUTES = [2, 5, 10] as const;
const POLL_MS = 3000;
const GIVE_UP_MS = 5 * 60_000;

type Phase =
  | { kind: "choose" }
  | { kind: "working"; since: number }
  | { kind: "done"; minutes: number; summary: string }
  | { kind: "error"; message: string };

/** Plain words for a refused or failed catch-up request. */
function catchUpError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 503) return "The server is busy right now. Try again in a minute.";
    if (typeof err.detail === "string" && err.detail) return err.detail.charAt(0).toUpperCase() + err.detail.slice(1) + ".";
    return `The catch-up couldn't be started (${err.status}).`;
  }
  return "No connection to the server. Try again in a moment.";
}

const segBtn = "rounded-md px-3 py-1 text-[13px] transition";

/**
 * "What did I miss?" during a browser recording: summarises the last few minutes on the server
 * and shows the summary here. It runs on the same worker as transcription, so it can take a
 * minute or two.
 */
export function CatchUpPanel({ recordingId, canAsk, onClose }: { recordingId: string; canAsk: boolean; onClose: () => void }) {
  const [minutes, setMinutes] = useState<number>(5);
  const [phase, setPhase] = useState<Phase>({ kind: "choose" });
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const ask = async () => {
    const started = Date.now();
    setPhase({ kind: "working", since: started });
    let jobId: string;
    try {
      jobId = (await api.liveCatchUp(recordingId, minutes)).job_id;
    } catch (err) {
      if (alive.current) setPhase({ kind: "error", message: catchUpError(err) });
      return;
    }
    const asked = minutes;
    while (alive.current) {
      await new Promise((r) => setTimeout(r, POLL_MS));
      if (!alive.current) return;
      if (Date.now() - started > GIVE_UP_MS) {
        setPhase({ kind: "error", message: "This is taking longer than usual. Try again in a few minutes." });
        return;
      }
      try {
        const job = await api.liveCatchUpStatus(jobId);
        if (!alive.current) return;
        if (job.status === "done") {
          setPhase({ kind: "done", minutes: asked, summary: job.summary?.trim() || "Nothing much was said in that time." });
          return;
        }
        if (job.status === "failed") {
          setPhase({ kind: "error", message: job.error ? `The catch-up failed: ${job.error}` : "The catch-up failed." });
          return;
        }
      } catch (err) {
        // A lost job (404) won't come back; anything else may be a blip: keep polling.
        if (err instanceof ApiError && err.status === 404) {
          if (alive.current) setPhase({ kind: "error", message: "The catch-up was lost on the server. Try again." });
          return;
        }
      }
    }
  };

  return (
    <section
      aria-label="What did I miss?"
      className="absolute top-full right-2 z-40 mt-1 w-[min(28rem,calc(100vw-1rem))] animate-fade-in rounded-lg border border-line bg-white p-4 text-sm text-slate-700 shadow-lg sm:right-4"
    >
      <div className="mb-2 flex items-start justify-between gap-2">
        <h2 className="text-[14px] font-semibold text-slate-900">What did I miss?</h2>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close"
          className="-mt-1 -mr-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-slate-500 hover:bg-black/[0.05] hover:text-slate-800"
        >
          <IconX className="h-3.5 w-3.5" />
        </button>
      </div>

      {phase.kind === "working" ? (
        <p role="status" className="flex items-center gap-2 text-slate-600">
          <span aria-hidden="true" className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-[1.5px] border-slate-300 border-t-brand-500" />
          Catching you up on the last {minutes} minutes… This can take a minute or two.
        </p>
      ) : (
        <>
          {phase.kind === "done" && (
            <div role="status" className="mb-3 max-h-[50vh] overflow-y-auto rounded-md bg-slate-50 p-3 text-[13.5px]">
              <p className="mb-1 text-xs text-slate-500">The last {phase.minutes} minutes</p>
              <Markdown text={phase.summary} citations={{}} />
            </div>
          )}
          {phase.kind === "error" && (
            <p role="alert" className="mb-3 rounded-md border border-rose-200 bg-rose-50 p-2.5 text-[13px] text-rose-800">
              {phase.message}
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex rounded-lg bg-slate-100 p-0.5" role="group" aria-label="How far back">
              {MINUTES.map((m) => (
                <button
                  key={m}
                  type="button"
                  aria-pressed={minutes === m}
                  onClick={() => setMinutes(m)}
                  className={`${segBtn} ${minutes === m ? "bg-white font-medium text-slate-900 shadow-sm" : "text-slate-600 hover:text-slate-900"}`}
                >
                  {m} min
                </button>
              ))}
            </div>
            <button
              type="button"
              disabled={!canAsk}
              onClick={() => void ask()}
              className="rounded-lg bg-slate-900 px-3 py-1.5 text-[13px] font-medium text-white transition hover:bg-slate-700 disabled:opacity-40"
            >
              {phase.kind === "choose" ? "Catch me up" : "Ask again"}
            </button>
          </div>
          {!canAsk && <p className="mt-2 text-xs text-slate-500">Available while recording, once the first part has been uploaded.</p>}
        </>
      )}
    </section>
  );
}
