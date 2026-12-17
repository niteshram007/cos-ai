"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ErrorBox, btn } from "@cos/ui";
import { api, errorText, type MeetingSummary, type SharedReportSummary } from "@cos/api-client";
import { IconChevronLeft, IconChevronRight, IconUpload } from "@/components/icons";
import { DayAgenda, WeekGrid } from "./_components/Calendar";
import { Peek } from "./_components/Peek";
import { buildEntries, type Entry } from "./_lib/entries";
import { addDays, rangeLabel, startOfDay, step, visibleDays, type View } from "./_lib/time";

const VIEWS: { id: View; label: string }[] = [
  { id: "day", label: "Day" },
  { id: "workweek", label: "Work week" },
  { id: "week", label: "Week" },
];
const VIEW_KEY = "cos.meetings.view";

/** Narrow screens get a one-day list instead of the grid. */
function useWide(): boolean {
  return useSyncExternalStore(
    (cb) => {
      const q = window.matchMedia("(min-width: 768px)");
      q.addEventListener("change", cb);
      return () => q.removeEventListener("change", cb);
    },
    () => window.matchMedia("(min-width: 768px)").matches,
    () => true,
  );
}

/** Minute clock for the current-time line and "Join" buttons. */
function useNow(): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const t = window.setInterval(() => setNow(new Date()), 60_000);
    return () => window.clearInterval(t);
  }, []);
  return now;
}

/** Upload an audio/video file of a conversation; it is transcribed on the server. */
function UploadRecording({ onUploaded }: { onUploaded: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const upload = async (file: File) => {
    setBusy(true);
    setNote(null);
    try {
      await api.uploadRecording(file, file.name.replace(/\.[^.]+$/, ""));
      setNote("Uploaded. The transcript is ready in roughly half the recording's length; the meeting then shows it.");
      onUploaded();
    } catch (e) {
      setNote(errorText(e));
    } finally {
      setBusy(false);
      if (input.current) input.current.value = "";
    }
  };
  return (
    <div className="relative">
      <input
        ref={input}
        type="file"
        accept="audio/*,video/*"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) void upload(f);
        }}
      />
      <button
        type="button"
        disabled={busy}
        onClick={() => input.current?.click()}
        className="flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-sm text-slate-600 transition hover:bg-slate-100 disabled:opacity-40"
        title="Transcribe a recording of a meeting or conversation"
      >
        <IconUpload className="h-4 w-4" />
        {busy ? "Uploading…" : "Upload recording"}
      </button>
      {note && (
        <p className="absolute top-full right-0 z-20 mt-1 w-72 rounded-lg border border-line bg-white p-2 text-xs text-slate-600 shadow-sm" role="status">
          {note}
          <button type="button" className="ml-1 text-brand-700 hover:underline" onClick={() => setNote(null)}>
            Dismiss
          </button>
        </p>
      )}
    </div>
  );
}

export default function MeetingsPage() {
  const wide = useWide();
  const now = useNow();
  const [view, setView] = useState<View>("workweek");
  const [anchor, setAnchor] = useState(() => startOfDay(new Date()));
  const [data, setData] = useState<{ key: string; meetings: MeetingSummary[]; shared: SharedReportSummary[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<Entry | null>(null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    const saved = window.localStorage.getItem(VIEW_KEY);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- restoring a saved preference after hydration
    if (saved === "day" || saved === "workweek" || saved === "week") setView(saved);
  }, []);

  const effective: View = wide ? view : "day";
  const days = visibleDays(effective, anchor);
  const from = days[0];
  const to = addDays(days[days.length - 1], 1);
  const key = `${from.toISOString()}/${to.toISOString()}/${reload}`;

  useEffect(() => {
    let live = true;
    const start = from.toISOString();
    const end = to.toISOString();
    Promise.all([
      api.meetingsBetween(start, end),
      // Shared notes are a bonus: the calendar still shows if they can't be read.
      api.sharedWithMe({ start, end }).catch(() => ({ shared: [] as SharedReportSummary[] })),
    ])
      .then(([m, s]) => {
        if (!live) return;
        setError(null);
        setData({ key, meetings: m.meetings, shared: s.shared });
      })
      .catch((e) => {
        if (!live) return;
        setError(errorText(e));
        setData({ key, meetings: [], shared: [] });
      });
    return () => {
      live = false;
    };
    // `from`/`to` are derived from `key`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  const loading = !data || data.key !== key;
  const entries = data && !loading ? buildEntries(data.meetings, data.shared) : [];
  const close = useCallback(() => setOpen(null), []);
  const chooseView = (v: View) => {
    setView(v);
    window.localStorage.setItem(VIEW_KEY, v);
  };

  return (
    <>
      <div className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-2">
        <h1 className="mr-2 text-2xl font-semibold tracking-tight text-slate-900">Meetings</h1>
        <button type="button" className={btn} onClick={() => setAnchor(startOfDay(new Date()))}>
          Today
        </button>
        <div className="flex items-center">
          <button
            type="button"
            aria-label={effective === "day" ? "Previous day" : "Previous week"}
            onClick={() => setAnchor((a) => step(effective, a, -1))}
            className="rounded-lg p-1.5 text-slate-600 hover:bg-slate-100"
          >
            <IconChevronLeft className="h-[18px] w-[18px]" />
          </button>
          <button
            type="button"
            aria-label={effective === "day" ? "Next day" : "Next week"}
            onClick={() => setAnchor((a) => step(effective, a, 1))}
            className="rounded-lg p-1.5 text-slate-600 hover:bg-slate-100"
          >
            <IconChevronRight className="h-[18px] w-[18px]" />
          </button>
        </div>
        <h2 className="min-w-0 text-[15px] font-medium text-slate-800" aria-live="polite">
          {rangeLabel(days)}
        </h2>
        {loading && <span className="text-xs text-slate-400">Loading…</span>}
        <div className="ml-auto flex items-center gap-2">
          <UploadRecording onUploaded={() => setReload((n) => n + 1)} />
          {wide && (
            <div className="flex rounded-lg border border-slate-200 bg-white p-0.5 text-sm" role="group" aria-label="Calendar view">
              {VIEWS.map((v) => (
                <button
                  key={v.id}
                  type="button"
                  aria-pressed={view === v.id}
                  onClick={() => chooseView(v.id)}
                  className={`rounded-md px-2.5 py-1 transition ${view === v.id ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100"}`}
                >
                  {v.label}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>

      {error && (
        <div className="mb-3">
          <ErrorBox>{error}</ErrorBox>
        </div>
      )}

      {wide ? (
        <WeekGrid days={days} entries={entries} now={now} selected={open?.key ?? null} onOpen={setOpen} />
      ) : loading ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : (
        <DayAgenda day={days[0]} entries={entries} now={now} onOpen={setOpen} />
      )}
      {wide && !loading && !error && entries.length === 0 && (
        <p className="mt-3 text-sm text-slate-500">No meetings {effective === "day" ? "on this day" : "this week"}.</p>
      )}

      {open && <Peek entry={open} now={now} onClose={close} />}
    </>
  );
}
