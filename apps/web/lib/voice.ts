"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api } from "@cos/api-client";

// --- Speech to text (browser SpeechRecognition) -------------------------------------------
// Chrome and Edge support it (Chrome sends audio to Google's speech service to transcribe);
// Safari supports it on recent versions; Firefox does not. The mic button hides when absent.

type Recognition = {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  start: () => void;
  stop: () => void;
  abort: () => void;
  onresult: ((e: { resultIndex: number; results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
};

function recognitionCtor(): (new () => Recognition) | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { SpeechRecognition?: new () => Recognition; webkitSpeechRecognition?: new () => Recognition };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export function useSpeechInput(onFinal: (text: string) => void) {
  const [supported, setSupported] = useState(false);
  const [listening, setListening] = useState(false);
  const [interim, setInterim] = useState("");
  const [error, setError] = useState<string | null>(null);
  // The recognition API exists but has no speech service behind it (e.g. some embedded web views):
  // the page falls back to transcription on the server.
  const [unavailable, setUnavailable] = useState(false);
  const rec = useRef<Recognition | null>(null);
  const finalText = useRef("");
  const latest = useRef(onFinal);
  useEffect(() => {
    latest.current = onFinal;
  }, [onFinal]);

  useEffect(() => {
    // Feature detection must run after hydration (no window during server render).
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setSupported(recognitionCtor() !== null);
  }, []);

  const stop = useCallback(() => rec.current?.stop(), []);

  const start = useCallback(() => {
    const Ctor = recognitionCtor();
    if (!Ctor || listening) return;
    const r = new Ctor();
    r.lang = navigator.language || "en-US";
    r.continuous = false;
    r.interimResults = true;
    finalText.current = "";
    r.onresult = (e) => {
      let live = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const res = e.results[i];
        if (res.isFinal) finalText.current += res[0].transcript;
        else live += res[0].transcript;
      }
      setInterim((finalText.current + " " + live).trim());
    };
    r.onerror = (e) => {
      if (e.error === "network" || e.error === "service-not-allowed" || e.error === "language-not-supported") {
        setUnavailable(true);
        setError("This browser's speech service isn't available here; voice now goes through your server. Press the mic again.");
        return;
      }
      setError(
        e.error === "not-allowed" || e.error === "service-not-allowed"
          ? "Microphone access was blocked. Allow it in the browser's site settings."
          : e.error === "no-speech"
            ? null
            : "Voice input stopped. Try again.",
      );
    };
    r.onend = () => {
      setListening(false);
      setInterim("");
      const text = finalText.current.trim();
      if (text) latest.current(text);
    };
    rec.current = r;
    setError(null);
    setListening(true);
    try {
      r.start();
    } catch {
      setListening(false);
    }
  }, [listening]);

  useEffect(() => () => rec.current?.abort(), []);
  return { supported, unavailable, listening, interim, error, start, stop };
}

// --- Speech to text on the server (devices without a speech service of their own) -------
// Records one utterance with MediaRecorder, stops by itself after a pause in speech, and sends
// the clip to the server, which transcribes it with its own speech model and keeps nothing.

const SILENCE_MS = 1400; // stop this long after speech ends
const NO_SPEECH_MS = 8000; // give up if nothing is said
const MAX_MS = 30000;
const SPEECH_LEVEL = 0.02; // RMS of a speaking voice on a typical microphone

function pickMime(): string | undefined {
  if (typeof MediaRecorder === "undefined") return undefined;
  return ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4", "audio/webm"].find((m) => MediaRecorder.isTypeSupported(m));
}

export function useServerSpeechInput(onFinal: (text: string) => void) {
  const [supported, setSupported] = useState(false);
  const [listening, setListening] = useState(false);
  const [interim, setInterim] = useState("");
  const [error, setError] = useState<string | null>(null);
  const stopRef = useRef<(() => void) | null>(null);
  const latest = useRef(onFinal);
  useEffect(() => {
    latest.current = onFinal;
  }, [onFinal]);

  useEffect(() => {
    if (typeof window === "undefined" || typeof MediaRecorder === "undefined" || !navigator.mediaDevices?.getUserMedia) return;
    let live = true;
    api
      .voice()
      .then((v) => {
        if (live) setSupported(v.server_transcription);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);

  const stop = useCallback(() => stopRef.current?.(), []);

  const start = useCallback(async () => {
    if (listening) return;
    setError(null);
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    } catch {
      setError("Microphone access was blocked. Allow it for this app and try again.");
      return;
    }
    const mime = pickMime();
    const recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
    const chunks: Blob[] = [];
    let heard = false;
    let lastVoice = Date.now();
    const began = Date.now();
    const ctx = new AudioContext();
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 1024;
    ctx.createMediaStreamSource(stream).connect(analyser);
    const buf = new Float32Array(analyser.fftSize);
    const timer = setInterval(() => {
      analyser.getFloatTimeDomainData(buf);
      let sum = 0;
      for (const v of buf) sum += v * v;
      const now = Date.now();
      if (Math.sqrt(sum / buf.length) > SPEECH_LEVEL) {
        heard = true;
        lastVoice = now;
      }
      if ((heard && now - lastVoice > SILENCE_MS) || (!heard && now - began > NO_SPEECH_MS) || now - began > MAX_MS) finish();
    }, 100);
    let finished = false;
    function finish() {
      if (finished) return;
      finished = true;
      clearInterval(timer);
      if (recorder.state !== "inactive") recorder.stop();
    }
    stopRef.current = () => {
      heard = true; // a manual stop sends what was said
      finish();
    };
    recorder.ondataavailable = (e) => {
      if (e.data.size) chunks.push(e.data);
    };
    recorder.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      void ctx.close();
      stopRef.current = null;
      if (!heard || !chunks.length) {
        setListening(false);
        setInterim("");
        return;
      }
      setInterim("Transcribing…");
      try {
        const r = await api.transcribeVoice(new Blob(chunks, { type: recorder.mimeType || mime || "audio/webm" }));
        if (r.text.trim()) latest.current(r.text.trim());
        else setError("I didn't catch that. Try again.");
      } catch (e) {
        setError(e instanceof ApiError && e.status === 504 ? "Voice is busy on the server. Try again in a moment." : "Voice input failed. Try again.");
      } finally {
        setListening(false);
        setInterim("");
      }
    };
    recorder.start(250);
    setListening(true);
    setInterim("");
  }, [listening]);

  useEffect(() => () => stopRef.current?.(), []);
  return { supported, unavailable: false, listening, interim, error, start: () => void start(), stop };
}

// --- Hands-free: "Hey COS" ----------------------------------------------------------------
// Continuous browser recognition that acts only on what follows the wake phrase. It runs only
// while the page is visible and pauses while the assistant is working or speaking (so it doesn't
// hear itself). In Chrome the browser sends audio to Google's speech service while it listens.

const WAKE = /\b(?:hey|hi|okay|ok)[\s,]+(?:cos|coss|kos|koss|cause|cost|c\.?\s?o\.?\s?s\.?|chief)\b[\s,.!?]*/i;
const ARMED_MS = 8000;

export function wakeCommand(heard: string): { woke: boolean; command: string } {
  const m = WAKE.exec(heard);
  if (!m) return { woke: false, command: "" };
  return { woke: true, command: heard.slice(m.index + m[0].length).trim() };
}

export function useWakeWord({ enabled, paused, onCommand }: { enabled: boolean; paused: boolean; onCommand: (text: string) => void }) {
  const [supported, setSupported] = useState(false);
  const [armed, setArmed] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [visible, setVisible] = useState(true);
  const latest = useRef(onCommand);
  const armedUntil = useRef(0);
  useEffect(() => {
    latest.current = onCommand;
  }, [onCommand]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setSupported(recognitionCtor() !== null);
    const onVis = () => setVisible(document.visibilityState === "visible");
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, []);

  const active = enabled && supported && visible && !paused;

  useEffect(() => {
    if (!active) return;
    const Ctor = recognitionCtor();
    if (!Ctor) return;
    let stopped = false;
    let rec: Recognition | null = null;
    const run = () => {
      if (stopped) return;
      const r = new Ctor();
      r.lang = navigator.language || "en-US";
      r.continuous = true;
      r.interimResults = false;
      r.onresult = (e) => {
        for (let i = e.resultIndex; i < e.results.length; i++) {
          const res = e.results[i];
          if (!res.isFinal) continue;
          const text = res[0].transcript.trim();
          if (!text) continue;
          if (Date.now() < armedUntil.current) {
            armedUntil.current = 0;
            setArmed(false);
            latest.current(text);
            continue;
          }
          const { woke, command } = wakeCommand(text);
          if (!woke) continue;
          if (command.length >= 2) {
            latest.current(command);
          } else {
            armedUntil.current = Date.now() + ARMED_MS;
            setArmed(true);
            setTimeout(() => {
              if (Date.now() >= armedUntil.current) setArmed(false);
            }, ARMED_MS + 50);
          }
        }
      };
      r.onerror = (e) => {
        if (e.error === "not-allowed" || e.error === "service-not-allowed" || e.error === "network") {
          stopped = true;
          setError(e.error === "network" ? "Hands-free needs the browser's speech service, which isn't available here." : "Microphone access was blocked.");
        }
      };
      r.onend = () => {
        if (!stopped) setTimeout(run, 300); // recognition ends by itself every so often
      };
      rec = r;
      try {
        r.start();
      } catch {
        /* already started */
      }
    };
    run();
    return () => {
      stopped = true;
      armedUntil.current = 0;
      setArmed(false);
      setError(null);
      rec?.abort();
    };
  }, [active]);

  return { supported, listening: active, armed, error };
}

// --- Text to speech (browser speechSynthesis; runs on the device) ------------------------
function plain(markdown: string): string {
  return markdown
    .replace(/\[\[[0-9a-f-]{36}\]\]/g, "")
    .replace(/```[\s\S]*?```/g, " (code omitted) ")
    .replace(/[*_`#>]+/g, "")
    .replace(/\[(.*?)\]\([^)]*\)/g, "$1")
    .replace(/^\s*[-•]\s+/gm, "")
    .replace(/\s+/g, " ")
    .trim();
}

function pickVoice(): SpeechSynthesisVoice | undefined {
  const voices = window.speechSynthesis.getVoices();
  const lang = (navigator.language || "en").slice(0, 2);
  const local = voices.filter((v) => v.lang.toLowerCase().startsWith(lang));
  const preferred = /natural|neural|premium|enhanced|google|samantha|daniel|aria|jenny/i;
  return local.find((v) => preferred.test(v.name)) ?? local[0] ?? voices[0];
}

export function useSpeechOutput() {
  const [supported, setSupported] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const pending = useRef(0);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setSupported(typeof window !== "undefined" && "speechSynthesis" in window);
    if (typeof window !== "undefined" && "speechSynthesis" in window) window.speechSynthesis.getVoices();
  }, []);

  const cancel = useCallback(() => {
    if (typeof window === "undefined" || !("speechSynthesis" in window)) return;
    window.speechSynthesis.cancel();
    pending.current = 0;
    setSpeaking(false);
  }, []);

  const speak = useCallback((markdown: string) => {
    if (typeof window === "undefined" || !("speechSynthesis" in window)) return;
    const text = plain(markdown).slice(0, 2500);
    if (!text) return;
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    const voice = pickVoice();
    if (voice) u.voice = voice;
    u.rate = 1.03;
    u.onstart = () => setSpeaking(true);
    u.onend = () => setSpeaking(false);
    u.onerror = () => setSpeaking(false);
    window.speechSynthesis.speak(u);
  }, []);

  /** Speak after whatever is already being said (streaming replies, sentence by sentence). */
  const enqueue = useCallback((markdown: string) => {
    if (typeof window === "undefined" || !("speechSynthesis" in window)) return;
    const text = plain(markdown).slice(0, 1200);
    if (!text) return;
    const u = new SpeechSynthesisUtterance(text);
    const voice = pickVoice();
    if (voice) u.voice = voice;
    u.rate = 1.03;
    pending.current += 1;
    setSpeaking(true);
    const done = () => {
      pending.current = Math.max(0, pending.current - 1);
      if (!pending.current && !window.speechSynthesis.speaking) setSpeaking(false);
    };
    u.onend = done;
    u.onerror = done;
    window.speechSynthesis.speak(u);
  }, []);

  useEffect(() => () => cancel(), [cancel]);
  return { supported, speaking, speak, enqueue, cancel };
}

/** Feeds streamed reply text and hands out whole sentences to speak as soon as they are complete.
 * Code blocks are skipped. */
export function sentenceFeeder(onSentence: (text: string) => void) {
  let text = "";
  let spoken = 0;
  const MIN = 30;
  const take = (final: boolean) => {
    for (let guard = 0; guard < 200; guard++) {
      const rest = text.slice(spoken);
      if (!rest) return;
      if (rest.startsWith("```")) {
        // Skip a code block once it is closed; wait while it is still streaming.
        const close = rest.indexOf("```", 3);
        if (close < 0) {
          if (final) spoken = text.length;
          return;
        }
        spoken += close + 3;
        continue;
      }
      const open = rest.indexOf("```");
      const upto = open >= 0 ? rest.slice(0, open) : rest;
      let cut = upto.length; // before a code block, or everything left at the end
      if (open < 0 && !final) {
        cut = -1;
        const re = /[.!?](?=\s)|\n/g;
        let m: RegExpExecArray | null;
        while ((m = re.exec(upto))) if (m.index + 1 >= MIN) cut = m.index + 1;
        if (cut < 0) return;
      }
      const piece = upto.slice(0, cut);
      if (piece.trim()) onSentence(piece);
      spoken += cut;
      if (open < 0) return;
    }
  };
  return {
    push(delta: string) {
      text += delta;
      take(false);
    },
    flush() {
      take(true);
    },
  };
}
