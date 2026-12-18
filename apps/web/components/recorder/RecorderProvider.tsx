"use client";

import Link from "next/link";
import { createContext, useContext, useEffect, useState, useSyncExternalStore } from "react";
import { blockSignInReload } from "@cos/api-client";
import { CatchUpPanel } from "@/components/recorder/CatchUp";
import { IconMic, IconSpeaker, IconStop, IconX } from "@/components/icons";
import { INITIAL_STATE, LiveRecorder, type RecorderState, type SourceState } from "@/lib/recorder/engine";
import { formatElapsed, meterFill } from "@/lib/recorder/pcm";

const RecorderContext = createContext<LiveRecorder | null>(null);
const DONE_VISIBLE_MS = 60_000;

/** The browser meeting recorder and its live state (re-renders on every change, ~10×/s while recording). */
export function useRecorder(): { recorder: LiveRecorder; state: RecorderState } {
  const recorder = useContext(RecorderContext);
  if (!recorder) throw new Error("useRecorder must be used inside <RecorderProvider>");
  const state = useSyncExternalStore(recorder.subscribe, recorder.getSnapshot, () => INITIAL_STATE);
  return { recorder, state };
}

/**
 * Holds the one browser recorder for the whole app shell, so a recording carries on while the
 * person moves between pages. While it records or uploads, leaving the site asks first and an
 * expired proxy sign-in doesn't reload the page (unsent audio lives in memory).
 */
export function RecorderProvider({ children }: { children: React.ReactNode }) {
  const [recorder] = useState(() => new LiveRecorder());

  useEffect(() => {
    const beforeUnload = (e: BeforeUnloadEvent) => {
      if (!recorder.busy) return;
      e.preventDefault();
      e.returnValue = "";
    };
    const online = () => recorder.kick();
    window.addEventListener("beforeunload", beforeUnload);
    window.addEventListener("online", online);
    const unblock = blockSignInReload(() => recorder.busy);
    return () => {
      window.removeEventListener("beforeunload", beforeUnload);
      window.removeEventListener("online", online);
      unblock();
    };
  }, [recorder]);

  return <RecorderContext.Provider value={recorder}>{children}</RecorderContext.Provider>;
}

function Meter({ label, icon, level, source }: { label: string; icon: React.ReactNode; level: number; source: SourceState }) {
  const live = source === "live";
  const pct = live ? Math.round(meterFill(level) * 100) : 0;
  return (
    <span className={`flex items-center gap-1 ${live ? "" : "opacity-50"}`} title={live ? label : `${label}: stopped`}>
      {icon}
      <span
        role="meter"
        aria-label={`${label} level`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        aria-valuetext={live ? `${pct}%` : "stopped"}
        className="relative h-1.5 w-12 overflow-hidden rounded-full bg-rose-200/80 sm:w-16"
      >
        <span className="absolute inset-y-0 left-0 rounded-full bg-rose-600 transition-[width] duration-100" style={{ width: `${pct}%` }} />
      </span>
    </span>
  );
}

const barBtn = "shrink-0 rounded-md px-2.5 py-1 text-xs font-medium transition disabled:opacity-40";

/** What screen readers hear when the recorder's situation changes (not the ticking clock). */
function announcement(s: RecorderState): string {
  switch (s.phase) {
    case "starting":
      return "Starting the recording.";
    case "recording":
      return s.notice ?? (s.upload.attempt > 0 ? "Can't reach the server. Retrying; the audio is kept." : "Recording.");
    case "stopping":
      return "Recording stopped. Finishing the upload.";
    case "done":
      return "Uploaded. The transcript will be ready in a few minutes.";
    case "failed":
      return s.error ?? "The recording failed.";
    default:
      return "";
  }
}

/**
 * The slim recorder bar at the top of every page while a browser recording runs: elapsed time,
 * microphone and meeting-sound meters, upload status, "Stop and transcribe" and "Discard". After
 * the upload it briefly confirms and links to the Meetings page.
 */
export function RecorderBar() {
  const { recorder, state: s } = useRecorder();
  const [catchUpFor, setCatchUpFor] = useState<string | null>(null);

  // The confirmation closes by itself after a minute.
  useEffect(() => {
    if (s.phase !== "done") return;
    const t = setTimeout(() => recorder.dismiss(), DONE_VISIBLE_MS);
    return () => clearTimeout(t);
  }, [s.phase, recorder]);

  // "What did I miss?" stays open across phases of the same recording (its summary too).
  const catchUpOpen = !!s.recordingId && catchUpFor === s.recordingId;
  // Available once the server has some audio of this recording.
  const canCatchUp = s.phase === "recording" && s.upload.sent > 0;

  // One live region that stays mounted whichever bar is shown, so changes are announced.
  return (
    <div className="relative z-30 shrink-0">
      <p className="sr-only" role="status" aria-live="polite">
        {announcement(s)}
      </p>
      {/* Keyed so an open "Discard?" question doesn't outlive its recording or phase. */}
      <Bar
        key={`${s.recordingId}:${s.phase}`}
        s={s}
        recorder={recorder}
        catchUp={{ open: catchUpOpen, enabled: canCatchUp, toggle: () => setCatchUpFor(catchUpOpen ? null : s.recordingId) }}
      />
      {catchUpOpen && s.recordingId && (
        <CatchUpPanel key={s.recordingId} recordingId={s.recordingId} canAsk={canCatchUp} onClose={() => setCatchUpFor(null)} />
      )}
    </div>
  );
}

function Bar({
  s,
  recorder,
  catchUp,
}: {
  s: RecorderState;
  recorder: LiveRecorder;
  catchUp: { open: boolean; enabled: boolean; toggle: () => void };
}) {
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  if (s.phase === "idle" || s.phase === "starting") return null;

  if (s.phase === "done") {
    return (
      <div className="flex shrink-0 items-center gap-3 border-b border-emerald-200 bg-emerald-50 px-3 py-1.5 text-[13px] text-emerald-900 sm:px-4">
        <span className="min-w-0 flex-1 truncate">
          Uploaded — the transcript of {s.result?.title ? `“${s.result.title}”` : "your recording"} will be ready in a few minutes.
        </span>
        <Link
          href="/app/meetings"
          onClick={() => recorder.dismiss()}
          className={`${barBtn} bg-emerald-700 text-white hover:bg-emerald-800`}
        >
          Go to Meetings
        </Link>
        <button
          type="button"
          onClick={() => recorder.dismiss()}
          aria-label="Dismiss"
          title="Dismiss"
          className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-emerald-700 hover:bg-emerald-100"
        >
          <IconX className="h-3.5 w-3.5" />
        </button>
      </div>
    );
  }

  if (s.phase === "failed") {
    return (
      <div role="alert" className="flex shrink-0 items-center gap-3 border-b border-rose-200 bg-rose-50 px-3 py-1.5 text-[13px] text-rose-900 sm:px-4">
        <span className="min-w-0 flex-1">{s.error ?? "The recording failed."}</span>
        <button
          type="button"
          onClick={() => recorder.dismiss()}
          className={`${barBtn} border border-rose-200 bg-white text-rose-800 hover:bg-rose-100`}
        >
          Dismiss
        </button>
      </div>
    );
  }

  const recording = s.phase === "recording";
  const { pending, sent, attempt, lastError } = s.upload;
  const retrying = attempt > 0 || !!s.finishing;
  let status: string;
  let detail: string | null = null;
  if (retrying) {
    status = pending
      ? `Can't reach the server — ${pending} ${pending === 1 ? "part" : "parts"} kept here, retrying`
      : "Can't reach the server — retrying";
    detail = `${lastError ?? s.finishing}. The audio is kept in this tab until the server has it: keep the tab open. If this lasts, open Chief of Staff in another tab to sign in again.`;
  } else if (!recording) status = pending ? `Finishing the upload: ${sent} of ${sent + pending} parts sent…` : "Finishing…";
  else if (pending > 1) status = `Uploading, ${pending} parts pending`;
  else status = s.notice ?? s.title ?? "";

  return (
    <div
      role="region"
      aria-label="Meeting recorder"
      className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-rose-200 bg-rose-50 px-3 py-1.5 text-[13px] text-rose-950 sm:px-4"
    >
      <span className="flex items-center gap-2 font-medium">
        <span aria-hidden="true" className="relative flex h-2.5 w-2.5">
          {recording && <span className="absolute inline-flex h-full w-full rounded-full bg-rose-400 opacity-60 motion-safe:animate-ping" />}
          <span className={`relative h-2.5 w-2.5 rounded-full ${recording ? "bg-rose-600" : "bg-slate-400"}`} />
        </span>
        {recording ? "Recording" : "Stopped"}
      </span>
      <span className="font-medium tabular-nums" title="Recorded so far">
        <span className="sr-only">Recorded so far: </span>
        {formatElapsed(s.seconds)}
      </span>
      {recording && (
        <span className="flex items-center gap-3">
          <Meter label="Microphone" icon={<IconMic className="h-3.5 w-3.5 text-rose-700" />} level={s.levels[0]} source={s.mic} />
          {s.channels === 2 && s.meeting === "live" && (
            <Meter label="Meeting sound" icon={<IconSpeaker className="h-3.5 w-3.5 text-rose-700" />} level={s.levels[1]} source={s.meeting} />
          )}
          {s.channels === 2 && s.meeting !== "live" && (
            <button
              type="button"
              onClick={() => void recorder.addMeetingSound()}
              title="Share the call's tab (or your screen with its sound) so both sides are recorded clearly, with speaker names"
              className={`${barBtn} inline-flex items-center gap-1 border border-rose-200 bg-white text-rose-800 hover:bg-rose-100`}
            >
              <IconSpeaker className="h-3.5 w-3.5" />
              Add call sound
            </button>
          )}
        </span>
      )}
      <span className={`min-w-0 flex-1 truncate ${retrying ? "text-amber-800" : "text-rose-900/80"}`} title={detail ? `${status}. ${detail}` : status}>
        {status}
        {detail && <span className="sr-only">. {detail}</span>}
      </span>
      {recording && s.notice && status !== s.notice && (
        <span className="hidden max-w-xs truncate text-rose-900/80 lg:inline" title={s.notice}>
          {s.notice}
        </span>
      )}
      {confirmDiscard ? (
        <span className="flex items-center gap-2">
          <span className="text-rose-900">Discard this recording? It can’t be recovered.</span>
          <button
            type="button"
            onClick={() => {
              setConfirmDiscard(false);
              void recorder.discard();
            }}
            className={`${barBtn} bg-rose-600 text-white hover:bg-rose-700`}
          >
            Discard
          </button>
          <button
            type="button"
            autoFocus
            onClick={() => setConfirmDiscard(false)}
            className={`${barBtn} border border-rose-200 bg-white text-rose-800 hover:bg-rose-100`}
          >
            Keep
          </button>
        </span>
      ) : (
        <span className="flex items-center gap-2">
          {recording && (
            <button
              type="button"
              onClick={catchUp.toggle}
              disabled={!catchUp.enabled && !catchUp.open}
              aria-expanded={catchUp.open}
              title={catchUp.enabled ? "A summary of the last few minutes" : "Available once the first part of the recording has been uploaded"}
              className={`${barBtn} border border-rose-200 bg-white text-rose-800 hover:bg-rose-100`}
            >
              What did I miss?
            </button>
          )}
          {recording && (
            <button
              type="button"
              onClick={() => void recorder.stop()}
              className={`${barBtn} inline-flex items-center gap-1 bg-slate-900 text-white hover:bg-slate-700`}
            >
              <IconStop className="h-3.5 w-3.5" />
              Stop and transcribe
            </button>
          )}
          <button
            type="button"
            onClick={() => setConfirmDiscard(true)}
            className={`${barBtn} border border-rose-200 bg-white text-rose-800 hover:bg-rose-100`}
          >
            Discard
          </button>
        </span>
      )}
    </div>
  );
}
