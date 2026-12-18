"use client";

import { useId, useState } from "react";
import { ErrorBox, btn, btnPrimary, input } from "@cos/ui";
import { Dialog } from "@/components/Dialog";
import { useRecorder } from "@/components/recorder/RecorderProvider";
import { useNotifyPermission } from "@/components/recorder/notify";
import type { RecorderMode, RecorderSupport } from "@/lib/recorder/engine";

const NO_MEETING_SOUND =
  "No meeting sound was shared — pick the meeting's browser tab and tick “Share tab audio”. On a Mac, only browser tabs can share sound.";

/** Choose what to record in this browser (meeting tab + microphone, or the microphone only) and start. */
export function RecordDialog({
  support,
  suggestedTitle,
  onClose,
  onStarted,
}: {
  support: Exclude<RecorderSupport, "none">;
  suggestedTitle?: string | null;
  onClose: () => void;
  /** Called once the recording runs (before the dialog closes). */
  onStarted?: () => void;
}) {
  const { recorder, state } = useRecorder();
  const [notify, requestNotify] = useNotifyPermission();
  const tabOk = support === "full";
  const [mode, setMode] = useState<RecorderMode>(tabOk ? "tab" : "mic");
  const [title, setTitle] = useState(suggestedTitle ?? "");
  const [shown, setShown] = useState(false);
  const titleId = useId();
  const starting = state.phase === "starting";
  // Messages from this dialog's own attempt only (not left over from an earlier recording).
  const problem = shown && state.phase === "idle" ? state.problem : null;
  const error = shown && state.phase === "idle" ? state.error : null;

  const start = async (m: RecorderMode) => {
    setMode(m);
    setShown(true);
    const result = await recorder.start({ mode: m, title });
    if (result !== "started") return;
    onStarted?.();
    onClose();
  };

  const option = (m: RecorderMode, label: string, help: string, disabled = false) => (
    <label
      className={`flex gap-3 rounded-lg border p-3 transition ${
        disabled
          ? "cursor-not-allowed border-slate-200 opacity-60"
          : mode === m
            ? "cursor-pointer border-brand-400 bg-brand-50/60"
            : "cursor-pointer border-slate-200 hover:border-slate-300"
      }`}
    >
      <input
        type="radio"
        name="record-mode"
        value={m}
        checked={mode === m}
        disabled={disabled || starting}
        onChange={() => setMode(m)}
        className="mt-0.5 accent-brand-600"
      />
      <span className="min-w-0">
        <span className="block text-sm font-medium text-slate-900">{label}</span>
        <span className="mt-0.5 block text-[13px] text-slate-500">{help}</span>
      </span>
    </label>
  );

  return (
    <Dialog
      title="Record a meeting"
      description="Recorded in this browser tab and sent to your workspace as it goes; the transcript is ready a few minutes after you stop. Keep this tab open — you can use other pages meanwhile."
      onClose={starting ? undefined : onClose}
      wide
    >
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!starting) void start(mode);
        }}
        className="space-y-4"
      >
        <fieldset className="space-y-2">
          <legend className="mb-2 text-sm font-medium text-slate-700">What to record</legend>
          {option(
            "tab",
            "A meeting in this browser + my microphone",
            "You'll pick the meeting's tab (Teams, Meet or Zoom on the web) and share its sound. Your voice and the others' are told apart.",
            !tabOk,
          )}
          {!tabOk && (
            <p className="text-[13px] text-amber-800">
              Recording in this browser needs Chrome or Edge for meeting sound; other browsers can record the microphone.
            </p>
          )}
          {option(
            "mic",
            "Microphone only",
            "For a meeting in the room, or one in an app outside the browser played through speakers. With headphones, only your side is heard.",
          )}
        </fieldset>

        <div>
          <label htmlFor={titleId} className="mb-1 block text-sm font-medium text-slate-700">
            Title <span className="font-normal text-slate-400">(optional)</span>
          </label>
          <input
            id={titleId}
            value={title}
            maxLength={200}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="e.g. Weekly sync"
            disabled={starting}
            className={input}
          />
        </div>

        {problem === "no-meeting-audio" && (
          <div role="alert" className="rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
            <p>{NO_MEETING_SOUND}</p>
            <div className="mt-2.5 flex flex-wrap gap-2">
              <button type="button" className={btn} disabled={starting} onClick={() => void start("tab")}>
                Try again
              </button>
              <button type="button" className={btn} disabled={starting} onClick={() => void start("mic")}>
                Continue with microphone only
              </button>
            </div>
          </div>
        )}
        {error && <ErrorBox>{error}</ErrorBox>}

        <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
          {notify === "default" && (
            <button type="button" onClick={requestNotify} className="mr-auto text-[13px] text-brand-700 hover:underline">
              Notify me when meetings start
            </button>
          )}
          <button type="button" className={btn} onClick={onClose} disabled={starting}>
            Cancel
          </button>
          <button type="submit" className={btnPrimary} disabled={starting} data-autofocus>
            {starting ? "Starting…" : mode === "tab" ? "Choose tab and record" : "Start recording"}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
