"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ErrorBox, btn, btnPrimary } from "@cos/ui";
import { api, errorText, inDesktopApp, type MeetingSummary, type SharedReportSummary } from "@cos/api-client";
import { IconChevronLeft, IconChevronRight, IconMic, IconToday, IconUpload } from "@/components/icons";
import { RecordDialog } from "@/components/recorder/RecordDialog";
import { useRecorder } from "@/components/recorder/RecorderProvider";
import { recorderSupport, type RecorderSupport } from "@/lib/recorder/engine";
import { DayAgenda, WeekGrid } from "./_components/Calendar";
import { Peek } from "./_components/Peek";
import { buildEntries, entryTitle, isCancelled, type Entry } from "./_lib/entries";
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

/** Record a meeting. In the desktop app: this computer's microphone and meeting audio (the shell
 * intercepts the navigation to /__desktop/record and starts its recorder). In a browser: the
 * in-browser recorder (a shared meeting tab + the microphone, or the microphone only), which keeps
 * running across pages (RecorderProvider in the app shell). Both are known only after hydration
 * (the server snapshot says "neither"), so the first render matches the server's. */
function RecordButton({ suggestedTitle }: { suggestedTitle: string | null }) {
  const desktop = useSyncExternalStore(
    () => () => undefined,
    () => inDesktopApp(),
    () => false,
  );
  const support = useSyncExternalStore<RecorderSupport>(
    () => () => undefined,
    () => recorderSupport(),
    () => "none",
  );
  const { state } = useRecorder();
  const [dialog, setDialog] = useState(false);
  const icon = (
    <span aria-hidden="true" className="relative flex h-4 w-4 items-center justify-center">
      <IconMic className="h-4 w-4" />
      <span className="absolute -top-0.5 -right-0.5 h-1.5 w-1.5 rounded-full bg-rose-500 ring-1 ring-slate-900" />
    </span>
  );
  if (desktop)
    return (
      <button
        type="button"
        onClick={() => {
          // A real navigation on purpose: the desktop shell intercepts it (it is not a page).
          // eslint-disable-next-line @next/next/no-location-assign-relative-destination
          window.location.href = "/__desktop/record";
        }}
        className={`${btnPrimary} inline-flex items-center gap-1.5`}
        title="Record this computer's microphone and meeting audio. Stop from the recording bar or the tray."
      >
        {icon}
        Record meeting
      </button>
    );
  if (support === "none") return null;
  const busy = state.phase === "starting" || state.phase === "recording" || state.phase === "stopping";
  return (
    <>
      <button
        type="button"
        disabled={busy}
        onClick={() => setDialog(true)}
        className={`${btnPrimary} inline-flex items-center gap-1.5`}
        title={busy ? "A recording is running: stop it from the bar at the top." : "Record a meeting in this browser"}
      >
        {icon}
        {busy ? "Recording…" : "Record meeting"}
      </button>
      {dialog && <RecordDialog support={support} suggestedTitle={suggestedTitle} onClose={() => setDialog(false)} />}
    </>
  );
}

/** The server's limit for uploaded recordings (UPLOAD_MAX_BYTES in backend/app/api/v1/recordings.py). */
const UPLOAD_MAX_BYTES = 2 * 1024 * 1024 * 1024;

/** Upload an audio/video file of a conversation (up to 2 GB); it is transcribed on the server. */
function UploadRecording({ onUploaded }: { onUploaded: (startedAt: Date) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const upload = async (file: File) => {
    if (file.size > UPLOAD_MAX_BYTES) {
      setNote("That file is over 2 GB. Upload a shorter recording, or only its audio.");
      if (input.current) input.current.value = "";
      return;
    }
    setBusy(true);
    setNote(null);
    try {
      const rec = await api.uploadRecording(file, file.name.replace(/\.[^.]+$/, ""));
      const at = new Date(rec.started_at);
      const when = at.toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
      setNote(
        `Uploaded. The transcript is usually ready in about a sixth of the recording's length (around 10 minutes for an hour). Find it on this calendar on ${when}: in its meeting, or as “${rec.title ?? "Recorded conversation"}”.`,
      );
      onUploaded(at);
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
        className={`${btn} inline-flex items-center gap-1.5`}
        title="Transcribe a recording of a meeting or conversation (audio or video, up to 2 GB)"
      >
        <IconUpload className="h-4 w-4 text-slate-500" />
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

  const emptyText = effective === "day" ? "No meetings on this day" : "No meetings this week";
  // A meeting happening now (or starting within 10 minutes) names the recording.
  const soon = now.getTime() + 10 * 60_000;
  const current = entries.find((e) => !e.allDay && !isCancelled(e) && e.start.getTime() <= soon && e.end > now);
  const suggestedTitle = current ? entryTitle(current) : null;

  return (
    <>
      {/* A calendar wants the whole width: lift the shell's reading-width cap on this page only. */}
      <style>{`#main > div:has(> [data-calendar-page]) { max-width: none; }`}</style>
      <span data-calendar-page hidden />
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <div className="mr-auto min-w-0">
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Meetings</h1>
        </div>
        <RecordButton suggestedTitle={suggestedTitle === "(no title)" ? null : suggestedTitle} />
        <UploadRecording
          onUploaded={(at) => {
            setAnchor(startOfDay(at));
            setReload((n) => n + 1);
          }}
        />
      </div>

      {error && (
        <div className="mb-3">
          <ErrorBox>{error}</ErrorBox>
        </div>
      )}

      <div className="overflow-hidden rounded-xl border border-line bg-white shadow-sm">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-line px-3 py-2.5 sm:px-4">
          <button type="button" className={`${btn} inline-flex items-center gap-1.5`} onClick={() => setAnchor(startOfDay(new Date()))}>
            <IconToday className="h-4 w-4 text-slate-500" />
            Today
          </button>
          <div className="flex items-center">
            <button
              type="button"
              aria-label={effective === "day" ? "Previous day" : "Previous week"}
              title={effective === "day" ? "Previous day" : "Previous week"}
              onClick={() => setAnchor((a) => step(effective, a, -1))}
              className="rounded-lg p-1.5 text-slate-600 transition hover:bg-slate-100 hover:text-slate-900"
            >
              <IconChevronLeft className="h-[18px] w-[18px]" />
            </button>
            <button
              type="button"
              aria-label={effective === "day" ? "Next day" : "Next week"}
              title={effective === "day" ? "Next day" : "Next week"}
              onClick={() => setAnchor((a) => step(effective, a, 1))}
              className="rounded-lg p-1.5 text-slate-600 transition hover:bg-slate-100 hover:text-slate-900"
            >
              <IconChevronRight className="h-[18px] w-[18px]" />
            </button>
          </div>
          <h2 className="min-w-0 truncate text-[15px] font-semibold text-slate-900" aria-live="polite">
            {rangeLabel(days)}
          </h2>
          {loading && (
            <span className="flex items-center gap-1.5 text-xs text-slate-400" role="status">
              <span aria-hidden="true" className="h-3 w-3 animate-spin rounded-full border-[1.5px] border-slate-300 border-t-brand-500" />
              Loading…
            </span>
          )}
          {wide && (
            <div className="ml-auto flex rounded-lg bg-slate-100 p-0.5 text-[13px]" role="group" aria-label="Calendar view">
              {VIEWS.map((v) => (
                <button
                  key={v.id}
                  type="button"
                  aria-pressed={view === v.id}
                  onClick={() => chooseView(v.id)}
                  className={`rounded-md px-3 py-1 transition ${view === v.id ? "bg-white font-medium text-slate-900 shadow-sm" : "text-slate-600 hover:text-slate-900"}`}
                >
                  {v.label}
                </button>
              ))}
            </div>
          )}
        </div>

        {wide ? (
          <WeekGrid
            days={days}
            entries={entries}
            now={now}
            selected={open?.key ?? null}
            loading={loading}
            empty={!loading && !error && !entries.some((e) => e.start < to && e.end > from) ? emptyText : null}
            onOpen={setOpen}
          />
        ) : loading ? (
          <p className="px-4 py-10 text-center text-sm text-slate-500">Loading…</p>
        ) : (
          <DayAgenda day={days[0]} entries={entries} now={now} onOpen={setOpen} />
        )}
      </div>

      {open && <Peek entry={open} now={now} onClose={close} />}
    </>
  );
}
