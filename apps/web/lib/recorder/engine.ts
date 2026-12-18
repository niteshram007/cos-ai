// The in-browser meeting recorder: captures the microphone (and, in "tab" mode, the sound of a
// shared tab or screen), turns it into 16 kHz 16-bit PCM in an AudioWorklet
// (public/recorder-worklet.js) and uploads it in 30-second chunks while the meeting runs, like
// the desktop app. Channel 0 is the microphone and channel 1 the meeting sound, so the server
// can tell "me" from "the others". One instance lives in the app shell (RecorderProvider), so a
// recording carries on across in-app navigation.

import { api, ApiError, errorText, REAUTH_CANCELLED, type LiveRecording, type Recording } from "@cos/api-client";
import { ChunkAccumulator, MAX_RECORDING_SECONDS, TARGET_RATE, chunkBytesFor, retryableStatus } from "./pcm";
import { FatalUploadError, UploadAborted, UploadQueue, withRetry, type QueueStatus } from "./upload";

/** Same-origin module (CSP: script-src 'self'); bump `v` when the file changes. */
export const WORKLET_URL = "/recorder-worklet.js?v=1";
/** Frames per message from the worklet: 100 ms at 16 kHz (also the meters' refresh rate). */
const BLOCK_FRAMES = 1600;
const FLUSH_TIMEOUT_MS = 2000;

export type RecorderMode = "tab" | "mic";
export type RecorderPhase = "idle" | "starting" | "recording" | "stopping" | "done" | "failed";
export type SourceState = "live" | "ended" | "none";
export type StartResult = "started" | "no-meeting-audio" | "cancelled" | "failed";

export type RecorderState = {
  phase: RecorderPhase;
  mode: RecorderMode | null;
  title: string | null;
  channels: 1 | 2;
  recordingId: string | null;
  /** Audio recorded so far. */
  seconds: number;
  /** RMS level of the microphone and of the meeting sound (0…1). */
  levels: [number, number];
  mic: SourceState;
  meeting: SourceState;
  upload: QueueStatus;
  /** While completing: why the last attempt failed (retrying). */
  finishing: string | null;
  /** Something the person should know that doesn't stop the recording. */
  notice: string | null;
  error: string | null;
  /** The shared tab or screen came without sound (for the start dialog). */
  problem: "no-meeting-audio" | null;
  result: Recording | null;
};

const IDLE_UPLOAD: QueueStatus = { pending: 0, sent: 0, attempt: 0, lastError: null, failed: null };
export const INITIAL_STATE: RecorderState = {
  phase: "idle",
  mode: null,
  title: null,
  channels: 1,
  recordingId: null,
  seconds: 0,
  levels: [0, 0],
  mic: "none",
  meeting: "none",
  upload: IDLE_UPLOAD,
  finishing: null,
  notice: null,
  error: null,
  problem: null,
  result: null,
};

/**
 * What this browser can record: "full" = microphone and a tab's or the screen's sound, "mic" =
 * microphone only, "none" = nothing. Sharing a tab's sound works in Chromium browsers (Chrome,
 * Edge). `suppressLocalAudioPlayback` is a display-capture audio constraint only they know, so it
 * stands in for that support (there is no direct feature test).
 */
export type RecorderSupport = "none" | "mic" | "full";
export function recorderSupport(): RecorderSupport {
  if (typeof window === "undefined" || !window.isSecureContext) return "none";
  const md = navigator.mediaDevices;
  if (!md?.getUserMedia || typeof AudioWorkletNode === "undefined") return "none";
  if (typeof md.getDisplayMedia !== "function") return "mic";
  const known = md.getSupportedConstraints() as Record<string, boolean | undefined>;
  return known.suppressLocalAudioPlayback ? "full" : "mic";
}

function isFatal(err: unknown): boolean {
  if (err instanceof ApiError) return err.detail === REAUTH_CANCELLED || !retryableStatus(err.status);
  return false; // no answer at all: the network or the server is away for now
}

function describe(err: unknown): string {
  return err instanceof ApiError ? errorText(err) : "No connection to the server";
}

function errorName(err: unknown): string {
  return err && typeof err === "object" && "name" in err ? String((err as { name: unknown }).name) : "";
}

function micProblem(err: unknown): string {
  switch (errorName(err)) {
    case "NotAllowedError":
    case "SecurityError":
      return "Microphone access is blocked. Allow it in the browser's site settings (the icon left of the address), then try again.";
    case "NotFoundError":
    case "OverconstrainedError":
      return "No microphone was found. Connect one and try again.";
    case "NotReadableError":
    case "AbortError":
      return "The microphone couldn't be opened. Another app may be using it.";
    default:
      return "The microphone couldn't be opened.";
  }
}

class StartProblem extends Error {}

export class LiveRecorder {
  private state: RecorderState = INITIAL_STATE;
  private listeners = new Set<() => void>();
  private ctx: AudioContext | null = null;
  private streams: MediaStream[] = [];
  private sources: MediaStreamAudioSourceNode[] = [];
  private merger: ChannelMergerNode | null = null;
  private node: AudioWorkletNode | null = null;
  private acc: ChunkAccumulator | null = null;
  private queue: UploadQueue | null = null;
  private frames = 0;
  private flushed: (() => void) | null = null;
  private wakeLock: WakeLockSentinel | null = null;
  private wakeRetry = new AbortController();
  private discarded = false;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): RecorderState => this.state;

  /** Recording, or audio not yet safely on the server: leaving the page would lose it. */
  get busy(): boolean {
    const p = this.state.phase;
    return p === "starting" || p === "recording" || p === "stopping";
  }

  private set(patch: Partial<RecorderState>) {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((l) => l());
  }

  /** Forget a finished or failed recording's message (the bar closes). */
  dismiss(): void {
    if (!this.busy) this.set(INITIAL_STATE);
  }

  clearNotice(): void {
    this.set({ notice: null });
  }

  /** Retry uploads now instead of waiting out the back-off (the browser is back online). */
  kick(): void {
    this.queue?.kick();
    this.wakeRetry.abort();
    this.wakeRetry = new AbortController();
  }

  /**
   * Start recording. `meetingLater`: microphone now, with a second (meeting sound) channel kept
   * silent until addMeetingSound() is clicked; used when a call starts without a click (sharing
   * a tab or screen always needs one).
   */
  async start({
    mode,
    title,
    meetingLater = false,
  }: {
    mode: RecorderMode;
    title?: string | null;
    meetingLater?: boolean;
  }): Promise<StartResult> {
    if (this.busy) return "failed";
    const channels = mode === "tab" || meetingLater ? 2 : 1;
    const cleanTitle = title?.trim() || null;
    this.discarded = false;
    this.set({
      ...INITIAL_STATE,
      phase: "starting",
      mode,
      title: cleanTitle,
      channels,
      mic: "live",
      meeting: mode === "tab" ? "live" : "none",
    });

    let recordingId: string | null = null;
    try {
      // Created before the first await, while the click that started this still counts as a
      // user gesture (autoplay rules). Default rate: the worklet resamples whatever it is.
      const ctx = new AudioContext({ latencyHint: "playback" });
      this.ctx = ctx;

      let display: MediaStream | null = null;
      if (mode === "tab") {
        try {
          // Extra (Chromium) options are passed loosely: not all are in TypeScript's DOM types.
          const options = {
            video: true,
            audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
            systemAudio: "include",
            selfBrowserSurface: "exclude",
            surfaceSwitching: "include",
            preferCurrentTab: false,
          };
          display = await navigator.mediaDevices.getDisplayMedia(options as DisplayMediaStreamOptions);
        } catch (err) {
          const name = errorName(err);
          if (name === "NotAllowedError" || name === "AbortError") {
            this.teardown();
            this.set({ ...INITIAL_STATE, mode, title: cleanTitle });
            return "cancelled";
          }
          throw new StartProblem("The tab or screen couldn't be shared.");
        }
        this.streams.push(display);
        // Only the sound is used.
        display.getVideoTracks().forEach((t) => t.stop());
        if (!display.getAudioTracks().length) {
          this.teardown();
          this.set({ ...INITIAL_STATE, mode, title: cleanTitle, problem: "no-meeting-audio" });
          return "no-meeting-audio";
        }
      }

      let mic: MediaStream;
      try {
        mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      } catch (err) {
        throw new StartProblem(micProblem(err));
      }
      this.streams.push(mic);

      const moduleReady = ctx.audioWorklet.addModule(WORKLET_URL);
      moduleReady.catch(() => undefined); // handled below; don't report it unhandled meanwhile
      const startedAt = new Date();
      let rec: LiveRecording;
      try {
        rec = await api.startLiveRecording({ started_at: startedAt.toISOString(), title: cleanTitle ?? undefined, channels });
      } catch (err) {
        throw new StartProblem(`The recording couldn't be started on the server: ${describe(err)}.`);
      }
      recordingId = rec.id;
      try {
        await moduleReady;
      } catch {
        throw new StartProblem("The recorder couldn't load in this browser. Reload the page and try again.");
      }

      // Microphone → channel 0, meeting sound → channel 1. Merger inputs are mono: stereo
      // sources are mixed down there.
      const merger = ctx.createChannelMerger(channels);
      this.merger = merger;
      const micSource = ctx.createMediaStreamSource(mic);
      micSource.connect(merger, 0, 0);
      this.sources.push(micSource);
      if (display) {
        const meetingSource = ctx.createMediaStreamSource(new MediaStream(display.getAudioTracks()));
        meetingSource.connect(merger, 0, 1);
        this.sources.push(meetingSource);
      }
      const node = new AudioWorkletNode(ctx, "cos-recorder", {
        numberOfInputs: 1,
        numberOfOutputs: 1,
        outputChannelCount: [1],
        channelCount: channels,
        channelCountMode: "explicit",
        channelInterpretation: "discrete",
        processorOptions: { channels, blockFrames: BLOCK_FRAMES },
      });
      this.node = node;
      node.port.onmessage = (e: MessageEvent) => this.onWorklet(e.data);
      merger.connect(node);
      // Its output is silent; connecting it keeps the graph pulling audio through it.
      node.connect(ctx.destination);

      const id = rec.id;
      this.acc = new ChunkAccumulator(chunkBytesFor(channels, rec.chunk_max_bytes));
      this.queue = new UploadQueue(
        (seq, data) => api.putLiveRecordingChunk(id, seq, data),
        (s) => this.onUpload(s),
        { isFatal, describe },
      );
      this.frames = 0;

      const watch = (stream: MediaStream, kind: "mic" | "meeting") => {
        for (const t of stream.getAudioTracks()) t.addEventListener("ended", () => this.sourceEnded(kind), { once: true });
      };
      watch(mic, "mic");
      if (display) watch(display, "meeting");

      if (ctx.state !== "running") await ctx.resume().catch(() => undefined);
      this.set({ phase: "recording", recordingId: id });
      // Started without a click (a call began): the browser may hold audio until the page is
      // clicked once. Nothing is lost meanwhile but nothing is captured either: say so.
      if (ctx.state !== "running") this.waitForClick(ctx);
      document.addEventListener("visibilitychange", this.onVisibility);
      void this.lockScreen();
      // A source may have ended while starting (its "ended" event then never fires).
      if (!mic.getAudioTracks().some((t) => t.readyState === "live")) this.sourceEnded("mic");
      if (display && !display.getAudioTracks().some((t) => t.readyState === "live")) this.sourceEnded("meeting");
      return "started";
    } catch (err) {
      this.teardown();
      if (recordingId) void api.deleteRecording(recordingId).catch(() => undefined);
      const message = err instanceof StartProblem ? err.message : "The recording couldn't be started.";
      this.set({ ...INITIAL_STATE, mode, title: cleanTitle, error: message });
      return "failed";
    }
  }

  /** Stop, send what is left and hand the recording to the server for transcription. */
  async stop(): Promise<void> {
    if (this.state.phase !== "recording") return;
    const endedAt = new Date();
    const id = this.state.recordingId;
    const queue = this.queue;
    this.set({ phase: "stopping", levels: [0, 0] });
    this.stopCapture();
    await this.flushWorklet();
    this.closeAudio();
    const last = this.acc?.flush();
    this.acc = null;
    if (this.discarded || !id || !queue) return;
    if (last) queue.enqueue(last);
    if (queue.count === 0) {
      void api.deleteRecording(id).catch(() => undefined);
      this.queue = null;
      this.set({ phase: "failed", error: "Nothing was recorded, so nothing was uploaded." });
      return;
    }
    try {
      await queue.drain();
      const result = await withRetry(() => api.completeLiveRecording(id, queue.count, endedAt.toISOString()), {
        isFatal,
        describe,
        onRetry: (_n, message) => this.set({ finishing: message }),
        cancelled: () => this.discarded,
        wake: () => this.wakeRetry.signal,
      });
      if (this.discarded) return;
      this.queue = null;
      this.set({ phase: "done", result, finishing: null, notice: null });
    } catch (err) {
      if (err instanceof UploadAborted || this.discarded) return;
      const why = err instanceof FatalUploadError ? err.message : "something went wrong";
      this.queue = null;
      this.set({ phase: "failed", finishing: null, error: `The recording couldn't be uploaded: ${why}` });
    }
  }

  /** Stop and delete the recording (nothing is transcribed). */
  async discard(): Promise<void> {
    const id = this.state.recordingId;
    this.discarded = true;
    this.queue?.abort();
    this.queue = null;
    this.acc = null;
    this.teardown();
    this.set(INITIAL_STATE);
    if (!id) return;
    try {
      await api.deleteRecording(id);
    } catch (err) {
      this.set({ ...INITIAL_STATE, phase: "failed", error: `The recording was stopped but couldn't be deleted: ${describe(err)}` });
    }
  }

  /** Add the meeting's sound (a shared tab, or the screen with system audio) to a recording
   * started with the microphone only. Call from a click. */
  async addMeetingSound(): Promise<StartResult> {
    const ctx = this.ctx;
    const merger = this.merger;
    if (this.state.phase !== "recording" || this.state.channels !== 2 || this.state.meeting === "live" || !ctx || !merger) return "failed";
    let display: MediaStream;
    try {
      const options = {
        video: true,
        audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
        systemAudio: "include",
        selfBrowserSurface: "exclude",
        surfaceSwitching: "include",
        preferCurrentTab: false,
      };
      display = await navigator.mediaDevices.getDisplayMedia(options as DisplayMediaStreamOptions);
    } catch (err) {
      const name = errorName(err);
      if (name === "NotAllowedError" || name === "AbortError") return "cancelled";
      this.set({ notice: "The tab or screen couldn't be shared. Still recording your microphone." });
      return "failed";
    }
    display.getVideoTracks().forEach((t) => t.stop());
    if (this.state.phase !== "recording" || this.ctx !== ctx) {
      display.getTracks().forEach((t) => t.stop());
      return "failed";
    }
    if (!display.getAudioTracks().length) {
      display.getTracks().forEach((t) => t.stop());
      this.set({ notice: "That share had no sound: tick “Also share tab audio” (or “Share system audio”). Still recording your microphone." });
      return "no-meeting-audio";
    }
    this.streams.push(display);
    if (ctx.state !== "running") await ctx.resume().catch(() => undefined);
    const source = ctx.createMediaStreamSource(new MediaStream(display.getAudioTracks()));
    source.connect(merger, 0, 1);
    this.sources.push(source);
    for (const t of display.getAudioTracks()) t.addEventListener("ended", () => this.sourceEnded("meeting"), { once: true });
    this.set({ meeting: "live", notice: "Recording the call's sound and your microphone." });
    return "started";
  }

  // --- internals ---------------------------------------------------------------------------

  /** Resume audio on the next click or key press (autoplay rules); clears the notice then. */
  private waitForClick(ctx: AudioContext) {
    const notice = "Recording paused by the browser until you click anywhere on this page.";
    this.set({ notice });
    const resume = () => {
      if (this.ctx !== ctx) return done();
      void ctx.resume().then(() => {
        if (ctx.state === "running") done();
      });
    };
    const done = () => {
      window.removeEventListener("pointerdown", resume, true);
      window.removeEventListener("keydown", resume, true);
      ctx.removeEventListener("statechange", changed);
      if (this.state.notice === notice) this.set({ notice: null });
    };
    const changed = () => {
      if (ctx.state === "running" || ctx.state === "closed") done();
    };
    window.addEventListener("pointerdown", resume, true);
    window.addEventListener("keydown", resume, true);
    ctx.addEventListener("statechange", changed);
  }

  private onWorklet(msg: { type?: string; pcm?: ArrayBuffer; frames?: number; levels?: number[] }) {
    if (msg.type === "flushed") {
      this.flushed?.();
      return;
    }
    if (msg.type !== "pcm" || !msg.pcm || !this.acc || !this.queue) return;
    this.frames += msg.frames ?? 0;
    for (const chunk of this.acc.push(new Uint8Array(msg.pcm))) this.queue.enqueue(chunk);
    const recording = this.state.phase === "recording";
    this.set({
      seconds: this.frames / TARGET_RATE,
      levels: recording ? [msg.levels?.[0] ?? 0, msg.levels?.[1] ?? 0] : [0, 0],
    });
    if (recording && this.frames >= MAX_RECORDING_SECONDS * TARGET_RATE) {
      this.set({ notice: "Recordings stop at 4 hours. This one was stopped and is being transcribed." });
      void this.stop();
    }
  }

  private onUpload(s: QueueStatus) {
    this.set({ upload: s });
    if (s.failed && this.state.phase === "recording") {
      // The server refused a chunk for good: recording on would only lose more.
      this.discarded = true;
      this.queue = null;
      this.acc = null;
      this.teardown();
      this.set({ phase: "failed", levels: [0, 0], error: `The server stopped accepting this recording: ${s.failed}` });
    }
  }

  private sourceEnded(kind: "mic" | "meeting") {
    if (this.state.phase !== "recording" || this.state[kind] === "ended") return;
    const mic = kind === "mic" ? "ended" : this.state.mic;
    const meeting = kind === "meeting" ? "ended" : this.state.meeting;
    if (mic !== "live" && meeting !== "live") {
      this.set({ mic, meeting, notice: "The audio stopped, so the recording was stopped and is being transcribed." });
      void this.stop();
      return;
    }
    this.set({
      mic,
      meeting,
      notice:
        kind === "meeting"
          ? "Meeting sound stopped (sharing ended). Still recording your microphone."
          : "The microphone stopped (unplugged or blocked). Still recording the meeting sound.",
    });
  }

  private flushWorklet(): Promise<void> {
    const node = this.node;
    if (!node) return Promise.resolve();
    return new Promise((resolve) => {
      const done = () => {
        clearTimeout(timer);
        this.flushed = null;
        resolve();
      };
      const timer = setTimeout(done, FLUSH_TIMEOUT_MS);
      this.flushed = done;
      node.port.postMessage({ type: "flush" });
    });
  }

  /** Stop the microphone and the shared tab or screen (the browser's sharing bar closes). */
  private stopCapture() {
    document.removeEventListener("visibilitychange", this.onVisibility);
    void this.wakeLock?.release().catch(() => undefined);
    this.wakeLock = null;
    for (const s of this.sources) s.disconnect();
    this.sources = [];
    for (const stream of this.streams) stream.getTracks().forEach((t) => t.stop());
    this.streams = [];
  }

  private closeAudio() {
    if (this.node) {
      this.node.port.postMessage({ type: "stop" });
      this.node.port.onmessage = null;
      this.node.disconnect();
      this.node = null;
    }
    this.merger?.disconnect();
    this.merger = null;
    void this.ctx?.close().catch(() => undefined);
    this.ctx = null;
  }

  private teardown() {
    this.stopCapture();
    this.closeAudio();
  }

  /** Keep the screen on while recording (where the browser supports it). */
  private async lockScreen() {
    if (!("wakeLock" in navigator) || document.visibilityState !== "visible" || this.wakeLock) return;
    try {
      const lock = await navigator.wakeLock.request("screen");
      if (this.state.phase !== "recording") {
        void lock.release();
        return;
      }
      this.wakeLock = lock;
      lock.addEventListener("release", () => {
        if (this.wakeLock === lock) this.wakeLock = null;
      });
    } catch {
      /* not allowed now (e.g. battery saver): optional */
    }
  }

  private onVisibility = () => {
    if (document.visibilityState === "visible" && this.state.phase === "recording") void this.lockScreen();
  };
}
