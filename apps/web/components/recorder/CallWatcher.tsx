"use client";

import { useEffect, useRef, useState } from "react";
import { api, inDesktopApp, type CallStatus } from "@cos/api-client";
import { IconMic } from "@/components/icons";
import { useRecorder } from "@/components/recorder/RecorderProvider";
import { useNotifyPermission } from "@/components/recorder/notify";
import { recorderSupport, type RecorderSupport } from "@/lib/recorder/engine";

const POLL_MS = 15_000;
/** Teams presence isn't set up (or recording is off): look again now and then. */
const IDLE_POLL_MS = 5 * 60_000;
/** A call counts as over once Teams has shown it ended for this long (presence can flicker). */
const END_GRACE_MS = 30_000;

async function micAllowed(): Promise<boolean> {
  try {
    const p = await navigator.permissions.query({ name: "microphone" as PermissionName });
    return p.state === "granted";
  } catch {
    return false; // can't tell: ask with a click instead of a permission prompt nobody sees
  }
}

function callTitle(): string {
  return `Teams call ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
}

function notify(title: string, body: string): void {
  if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
  try {
    const n = new Notification(title, { body, tag: "cos-call" });
    n.onclick = () => {
      window.focus();
      n.close();
    };
  } catch {
    /* some browsers only allow notifications from a service worker */
  }
}

/**
 * Records calls in the browser. A browser can't see calls on the computer, so this asks the
 * server every 15 s whether Teams shows the person in a call (their Teams presence). When a call
 * starts and their setting is "Record it automatically", recording starts with the microphone
 * (the call's own sound is one click away: sharing a tab or screen always needs a click); when the
 * call ends, the recording stops and is transcribed. With "Ask me", or before the microphone has
 * been allowed for this site, a banner (and notification) offers to record instead.
 */
export function CallWatcher() {
  const { recorder, state } = useRecorder();
  const [support] = useState<RecorderSupport>(() => (typeof window === "undefined" || inDesktopApp() ? "none" : recorderSupport()));
  const [status, setStatus] = useState<CallStatus | null>(null);
  const [offer, setOffer] = useState(false);
  const [notifyPermission, requestNotify] = useNotifyPermission();
  const autoId = useRef<string | null>(null);
  const wasInCall = useRef(false);
  const endedAt = useRef<number | null>(null);
  const enabled = support !== "none";

  const startRecording = async (): Promise<boolean> => {
    const { phase } = recorder.getSnapshot();
    if (phase === "done" || phase === "failed") recorder.dismiss();
    if (recorder.busy) return false;
    const result = await recorder.start({ mode: "mic", title: callTitle(), meetingLater: support === "full" });
    if (result !== "started") return false;
    autoId.current = recorder.getSnapshot().recordingId;
    return true;
  };

  useEffect(() => {
    if (!enabled) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const onStatus = async (s: CallStatus) => {
      const inCall = s.available && !!s.in_call;
      if (inCall) endedAt.current = null;
      if (inCall && !wasInCall.current) {
        wasInCall.current = true;
        if (recorder.busy) return; // already recording (started by hand): leave it alone
        if (s.mode === "auto" && (await micAllowed())) {
          if (await startRecording()) {
            notify("Recording your Teams call", "It stops and is transcribed when the call ends.");
            return;
          }
        }
        setOffer(true);
        notify("You're on a Teams call", "Open Chief of Staff to record it.");
      } else if (!inCall && wasInCall.current) {
        endedAt.current ??= Date.now();
        if (Date.now() - endedAt.current < END_GRACE_MS) return;
        wasInCall.current = false;
        endedAt.current = null;
        setOffer(false);
        // Only a recording this started stops by itself; one started by hand is the person's.
        const now = recorder.getSnapshot();
        if (autoId.current && autoId.current === now.recordingId && now.phase === "recording") void recorder.stop();
        autoId.current = null;
      }
    };

    const poll = async () => {
      let next = POLL_MS;
      try {
        const s = await api.callStatus();
        if (stopped) return;
        setStatus(s);
        if (!s.available && !wasInCall.current) next = IDLE_POLL_MS;
        await onStatus(s);
      } catch {
        /* offline, or a server without this endpoint: try again later */
        next = IDLE_POLL_MS / 5;
      }
      if (!stopped) timer = setTimeout(() => void poll(), next);
    };
    void poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the poll loop lives as long as the page
  }, [enabled, recorder]);

  const busy = state.phase === "starting" || state.phase === "recording" || state.phase === "stopping";
  if (!enabled || !offer || busy || !status) return null;
  return (
    <div
      role="status"
      className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-brand-200 bg-brand-50 px-3 py-1.5 text-[13px] text-brand-900 sm:px-4"
    >
      <IconMic className="h-4 w-4 shrink-0 text-brand-700" />
      <span className="min-w-0 flex-1 truncate">
        <span className="font-medium">You&apos;re on a Teams call.</span>
        {status.mode === "auto" && " Record it once and allow the microphone (“Allow while visiting the site”): later calls then start recording by themselves."}
      </span>
      {notifyPermission === "default" && (
        <button type="button" onClick={requestNotify} className="shrink-0 text-xs text-brand-700 hover:underline">
          Notify me about calls
        </button>
      )}
      <button
        type="button"
        onClick={() => {
          setOffer(false);
          void startRecording();
        }}
        className="shrink-0 rounded-md bg-brand-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-brand-700"
      >
        Record
      </button>
      <button type="button" onClick={() => setOffer(false)} className="shrink-0 rounded-md px-2 py-1 text-xs text-brand-800 hover:bg-brand-100">
        Not now
      </button>
    </div>
  );
}
