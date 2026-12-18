"use client";

import { useEffect, useState } from "react";
import { api, inDesktopApp, type LiveRecordingSchedule } from "@cos/api-client";
import { IconMic } from "@/components/icons";
import { RecordDialog } from "@/components/recorder/RecordDialog";
import { useRecorder } from "@/components/recorder/RecorderProvider";
import { useNotifyPermission } from "@/components/recorder/notify";
import { recorderSupport, type RecorderSupport } from "@/lib/recorder/engine";

type Meeting = LiveRecordingSchedule["meetings"][number];

const DISMISSED_KEY = "cos.recorder.dismissedMeetings";
const NOTIFIED_KEY = "cos.recorder.notifiedMeetings";
const DEFAULT_REFRESH_S = 300;
const MIN_REFRESH_S = 30;
const TICK_MS = 15_000;
/** Offered from a minute before the start until ten minutes after it (while not over). */
const LEAD_MS = 60_000;
const LATE_MS = 10 * 60_000;

function readIds(key: string): string[] {
  try {
    const v: unknown = JSON.parse(sessionStorage.getItem(key) ?? "[]");
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

function addId(key: string, id: string): string[] {
  const ids = [...new Set([...readIds(key), id])].slice(-100);
  try {
    sessionStorage.setItem(key, JSON.stringify(ids));
  } catch {
    /* storage unavailable: remembered until reload */
  }
  return ids;
}

export function isStarting(m: Meeting, now: number): boolean {
  const start = Date.parse(m.start);
  const end = Date.parse(m.end);
  if (Number.isNaN(start)) return false;
  return now >= start - LEAD_MS && now <= start + LATE_MS && !(end <= now);
}

/**
 * In a browser (not the desktop app, which records meetings by itself): when a meeting the
 * person's recording settings cover is starting, a banner offers to record it — a browser can't
 * start capturing without a click. With notifications allowed, a system notification too.
 */
export function MeetingStartPrompt() {
  const { state } = useRecorder();
  const busy = state.phase === "starting" || state.phase === "recording" || state.phase === "stopping";
  const [support] = useState<RecorderSupport>(() => (typeof window === "undefined" || inDesktopApp() ? "none" : recorderSupport()));
  const [schedule, setSchedule] = useState<LiveRecordingSchedule | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [dismissed, setDismissed] = useState<string[]>(() => (typeof window === "undefined" ? [] : readIds(DISMISSED_KEY)));
  const [dialogFor, setDialogFor] = useState<Meeting | null>(null);
  const [notify, requestNotify] = useNotifyPermission();
  const enabled = support !== "none";

  // The schedule, on mount and every refresh_seconds, while nothing is being recorded.
  useEffect(() => {
    if (!enabled || busy) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      let next = DEFAULT_REFRESH_S;
      try {
        const s = await api.liveRecordingSchedule();
        if (stopped) return;
        setSchedule(s);
        setNow(Date.now());
        if (s.refresh_seconds > 0) next = s.refresh_seconds;
      } catch {
        /* offline, or a server without this endpoint: try again later */
      }
      if (!stopped) timer = setTimeout(() => void load(), Math.max(MIN_REFRESH_S, next) * 1000);
    };
    void load();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [enabled, busy]);

  useEffect(() => {
    if (!enabled) return;
    const t = setInterval(() => setNow(Date.now()), TICK_MS);
    return () => clearInterval(t);
  }, [enabled]);

  const meeting =
    enabled && !busy && !dialogFor && schedule && schedule.mode !== "off"
      ? schedule.meetings.find((m) => m.action !== "skip" && !dismissed.includes(m.id) && isStarting(m, now))
      : undefined;

  const dismiss = (id: string) => setDismissed(addId(DISMISSED_KEY, id));

  // A system notification once per meeting (per browser session), when allowed.
  const meetingId = meeting?.id;
  useEffect(() => {
    const m = schedule?.meetings.find((x) => x.id === meetingId);
    if (!meetingId || !m || notify !== "granted" || readIds(NOTIFIED_KEY).includes(meetingId)) return;
    addId(NOTIFIED_KEY, meetingId);
    try {
      const n = new Notification("Meeting starting", { body: m.title?.trim() || "A meeting", tag: `cos-meeting-${meetingId}` });
      n.onclick = () => {
        window.focus();
        setDialogFor(m);
        n.close();
      };
    } catch {
      /* some browsers only allow notifications from a service worker: the banner is enough */
    }
  }, [meetingId, notify, schedule]);

  return (
    <>
      {meeting && (
        <div
          role="status"
          className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-brand-200 bg-brand-50 px-3 py-1.5 text-[13px] text-brand-900 sm:px-4"
        >
          <IconMic className="h-4 w-4 shrink-0 text-brand-700" />
          <span className="min-w-0 flex-1 truncate">
            <span className="font-medium">{meeting.title?.trim() || "A meeting"}</span> is starting
            {meeting.external && <span className="text-brand-700"> · guests from outside your organisation</span>}
          </span>
          {notify === "default" && (
            <button type="button" onClick={requestNotify} className="shrink-0 text-xs text-brand-700 hover:underline">
              Notify me when meetings start
            </button>
          )}
          <button
            type="button"
            onClick={() => setDialogFor(meeting)}
            className="shrink-0 rounded-md bg-brand-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-brand-700"
          >
            Record
          </button>
          <button
            type="button"
            onClick={() => dismiss(meeting.id)}
            className="shrink-0 rounded-md px-2 py-1 text-xs text-brand-800 hover:bg-brand-100"
          >
            Not now
          </button>
        </div>
      )}
      {dialogFor && support !== "none" && (
        <RecordDialog
          support={support}
          suggestedTitle={dialogFor.title}
          onStarted={() => dismiss(dialogFor.id)}
          onClose={() => setDialogFor(null)}
        />
      )}
    </>
  );
}
