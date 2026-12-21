"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  ApiError,
  desktopAction,
  errorText,
  inDesktopApp,
  type ApprovalCard,
  type ChatMessage,
  type ChatProviderInfo,
  type Citation,
  type HomeCardKey,
  type LibraryDocument,
  type RouteTier,
  type Task,
} from "@cos/api-client";
import { Markdown } from "@cos/ui";
import { useLiveEvents } from "@/components/LiveEvents";
import { Orb, type OrbState } from "@/components/Orb";
import { useMe } from "@/components/Authed";
import { useWorkspace } from "@/components/Workspace";
import { CARD_TITLES, HomeCards, defaultQuestion } from "@/components/HomeCards";
import {
  ActivityLine,
  APPROVAL_TOOLS,
  ApprovalNotice,
  DOCUMENT_TOOLS,
  DocumentCard,
  MEMORY_TOOLS,
  Shimmer,
  TASK_TOOLS,
  TaskCard,
  type Decision,
  type MemoryNote,
  type Part,
  type Step,
} from "@/components/chat";
import { IconArrowUp, IconCheck, IconUpload, IconChevronRight, IconLibrary, IconMic, IconPlus, IconSpeaker, IconSpeakerOff, IconStop, IconX } from "@/components/icons";
import { sentenceFeeder, useServerSpeechInput, useSpeechInput, useSpeechOutput, useWakeWord } from "@/lib/voice";
import { LibraryPicker } from "@/components/LibraryPicker";
import { Menu } from "@/components/Menu";

type Route = { tier: RouteTier; model: string | null };
type UiMessage = ChatMessage & { parts?: Part[]; route?: Route };
type Pending = { key: string; name: string; status: "uploading" | "ready" | "error"; doc?: LibraryDocument; error?: string };

const ACCEPT = ".pdf,.docx,.xlsx,.txt,.md,.csv,.json,.png,.jpg,.jpeg,.webp,.gif";
const VOICE_KEY = "cos.voiceReplies";
const HANDS_FREE_KEY = "cos.handsFree";
const CONTINUE_WITHIN_MS = 12 * 60 * 60 * 1000; // offer to continue a conversation this recent

const TONE_DOT: Record<string, string> = {
  warn: "bg-amber-400",
  live: "bg-brand-500 animate-pulse",
  good: "bg-emerald-500",
  bad: "bg-rose-500",
  muted: "bg-slate-300",
};

function readVoicePref(): boolean {
  try {
    return localStorage.getItem(VOICE_KEY) === "1";
  } catch {
    return false;
  }
}

function newClientId(): string {
  try {
    return crypto.randomUUID();
  } catch {
    return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  }
}

const newKey = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;

/** Attach what a tool produced to the most recent matching step, or add a step of its own. */
function attach(parts: Part[], tools: Set<string>, has: (s: Step) => boolean, patch: Partial<Step>): Part[] {
  for (let i = parts.length - 1; i >= 0; i--) {
    const p = parts[i];
    if (p.kind === "text") break;
    if (p.step.tool && tools.has(p.step.tool) && !has(p.step)) {
      const next = [...parts];
      next[i] = { kind: "step", step: { ...p.step, ...patch } };
      return next;
    }
  }
  return [...parts, { kind: "step", step: { key: newKey(), tool: null, status: "done", startedAt: Date.now(), endedAt: Date.now(), ...patch } }];
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      onClick={() => {
        navigator.clipboard
          ?.writeText(text)
          .then(() => {
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
          })
          .catch(() => undefined);
      }}
      aria-label={copied ? "Copied" : "Copy reply"}
      title={copied ? "Copied" : "Copy"}
      className="flex h-7 items-center gap-1 rounded-md px-1.5 text-[12px] text-slate-400 transition hover:bg-black/[0.04] hover:text-slate-700"
    >
      {copied ? (
        <IconCheck className="h-3.5 w-3.5" />
      ) : (
        <svg viewBox="0 0 24 24" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <rect x="8.5" y="8.5" width="11.5" height="11.5" rx="2" />
          <path d="M15.5 8.5V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7.5a2 2 0 0 0 2 2h2.5" />
        </svg>
      )}
      {copied ? "Copied" : null}
    </button>
  );
}

// --- page ---------------------------------------------------------------------------------
const MODEL_KEY = "cos.chatModel";

export default function CommandPage() {
  const router = useRouter();
  const me = useMe();
  const ws = useWorkspace();
  const { briefing, selection, selectConversation, adoptConversation, reloadConversations, reloadBriefing, reloadUsage, reloadApprovals, setChatBusy } = ws;
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [loadingConv, setLoadingConv] = useState(false);
  const [tasks, setTasks] = useState<Record<string, Task>>({});
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  // Home cards selected on the empty chat (daily brief, commitments, to-do, planner).
  const [homeCards, setHomeCards] = useState<HomeCardKey[]>([]);
  // Model for new messages: "auto" lets the server choose; the person's choice is remembered.
  const [model, setModel] = useState<string>(() =>
    typeof window === "undefined" ? "auto" : (localStorage.getItem(MODEL_KEY) ?? "auto"),
  );
  const [models, setModels] = useState<{ id: string; label: string }[]>([]);
  // Where chat goes for me (Settings → AI model). A model endpoint has nothing to pick.
  const [provider, setProvider] = useState<ChatProviderInfo | null>(null);
  useEffect(() => {
    let live = true;
    api
      .chatModels()
      .then((d) => {
        if (!live) return;
        setModels(d.models);
        setProvider(d.provider ?? null);
        setModel((m) => (m === "auto" || d.models.some((x) => x.id === m) ? m : "auto"));
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);
  const chooseModel = (id: string) => {
    setModel(id);
    localStorage.setItem(MODEL_KEY, id);
  };
  const [error, setError] = useState<string | null>(null);
  const [voiceReplies, setVoiceReplies] = useState(false);
  const [handsFree, setHandsFree] = useState(false);
  const [pending, setPending] = useState<Pending[]>([]);
  const [decisions, setDecisions] = useState<Record<string, Decision>>({});
  const [dragging, setDragging] = useState(false);
  const [lastRoute, setLastRoute] = useState<Route | null>(null);
  const [picker, setPicker] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const convRef = useRef<string | null>(null);
  const voiceRef = useRef(false);
  // This tab's id: live `conversation.updated` events it caused are ignored here.
  const clientId = useRef<string>("");
  const busyRef = useRef(false);
  const stick = useRef(true);

  const tts = useSpeechOutput();

  useEffect(() => {
    // Per-viewer preference stored in the browser; read after hydration.
    const v = readVoicePref();
    voiceRef.current = v;
    clientId.current = newClientId();
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setVoiceReplies(v);
    try {
      setHandsFree(localStorage.getItem(HANDS_FREE_KEY) === "1");
    } catch {
      /* storage unavailable */
    }
  }, []);

  useEffect(() => {
    setChatBusy(busy);
    busyRef.current = busy;
  }, [busy, setChatBusy]);
  useEffect(() => () => setChatBusy(false), [setChatBusy]);

  // Show the conversation the sidebar asked for (or a fresh chat).
  useEffect(() => {
    const id = selection.id;
    if (id === convRef.current) return;
    tts.cancel();
    convRef.current = id;
    setConversationId(id);
    setMessages([]);
    setError(null);
    setDecisions({});
    setLastRoute(null);
    stick.current = true;
    if (!id) {
      reloadBriefing();
      textarea.current?.focus();
      return;
    }
    // Reacting to a selection made elsewhere (the sidebar) is this effect's whole job.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setLoadingConv(true);
    api
      .conversation(id)
      .then((conv) => {
        if (convRef.current === id) setMessages(conv.messages);
      })
      .catch(() => {
        if (convRef.current !== id) return;
        convRef.current = null;
        setConversationId(null);
        adoptConversation(null);
        setError("That conversation couldn't be opened. It may have been deleted.");
      })
      .finally(() => {
        if (convRef.current === id || convRef.current === null) setLoadingConv(false);
      });
    // tts is stable enough for this purpose; only react to a new selection.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selection, adoptConversation, reloadBriefing]);

  // Keep the address bar in step so a reload reopens the same conversation.
  useEffect(() => {
    const want = conversationId ? `/app?c=${encodeURIComponent(conversationId)}` : "/app";
    if (`${window.location.pathname}${window.location.search}` !== want && !window.location.search.includes("doc=")) {
      window.history.replaceState(null, "", want);
    }
  }, [conversationId]);

  const attachFiles = useCallback((files: FileList | File[]) => {
    for (const file of Array.from(files).slice(0, 5)) {
      const key = `${file.name}-${file.size}-${Math.random().toString(36).slice(2)}`;
      setPending((p) => [...p, { key, name: file.name, status: "uploading" }]);
      api
        .uploadDocument(file, convRef.current)
        .then((doc) => setPending((p) => p.map((x) => (x.key === key ? { ...x, status: "ready", doc } : x))))
        .catch((err) => setPending((p) => p.map((x) => (x.key === key ? { ...x, status: "error", error: errorText(err, "Upload failed") } : x))));
    }
  }, []);

  // "Ask about this" from the Library: /app?doc=<id> pre-attaches that document.
  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get("doc");
    if (!id) return;
    selectConversation(null); // asking about a document starts a fresh chat
    api
      .documents()
      .then((r) => {
        const doc = r.documents.find((d) => d.id === id);
        if (doc) setPending([{ key: doc.id, name: doc.filename, status: "ready", doc }]);
      })
      .catch(() => undefined);
    window.history.replaceState(null, "", "/app");
  }, [selectConversation]);

  // Follow the conversation while the reader is at the bottom; leave them be if they scrolled up.
  useEffect(() => {
    if (stick.current) bottom.current?.scrollIntoView({ behavior: busy ? "auto" : "smooth", block: "end" });
  }, [messages, busy]);

  const decide = useCallback(
    async (id: string, approve: boolean, payload?: Record<string, unknown>) => {
      try {
        if (approve) {
          const done = await api.approve(id, payload);
          if (done.status === "failed") throw new Error(done.error ?? "failed");
        } else await api.reject(id);
        setDecisions((d) => ({ ...d, [id]: approve ? "approved" : "rejected" }));
      } catch {
        setDecisions((d) => ({ ...d, [id]: "error" }));
      }
      reloadApprovals();
    },
    [reloadApprovals],
  );

  useLiveEvents((e) => {
    if (e.type === "task.updated") {
      setTasks((t) => (t[e.data.id] ? { ...t, [e.data.id]: e.data } : t));
    }
    // One conversation across devices: another device (or tab) added to the one open here.
    if (e.type === "conversation.updated" && e.data.client_id !== clientId.current && e.data.conversation_id === convRef.current && !busyRef.current) {
      const id = e.data.conversation_id;
      api
        .conversation(id)
        .then((conv) => {
          if (convRef.current === id && !busyRef.current) setMessages(conv.messages);
        })
        .catch(() => undefined);
    }
    if (e.type === "conversation.notice" && e.data.conversation_id === convRef.current) {
      setMessages((m) => [...m, { role: "assistant", text: e.data.text, citations: {}, kind: "notice", task_id: e.data.task_id }]);
      if (voiceRef.current) tts.speak(e.data.text);
      reloadApprovals();
    }
  });

  const send = useCallback(
    async (text: string, cardsArg?: HomeCardKey[]) => {
      const ready = pending.filter((p) => p.status === "ready" && p.doc);
      if (busy || pending.some((p) => p.status === "uploading")) return;
      // Selected home cards go with the first message of a conversation only.
      const cards = convRef.current ? [] : (cardsArg ?? homeCards);
      const message =
        text.trim() || (cards.length ? defaultQuestion(cards) : ready.length ? "Please review the attached document(s)." : "");
      if (!message) return;
      const documentIds = ready.map((p) => p.doc!.id);
      const attachments = ready.map((p) => ({ id: p.doc!.id, filename: p.doc!.filename }));
      tts.cancel();
      // The composer moves from the centre to the bottom on the first message: keep the focus.
      if (document.activeElement === textarea.current) requestAnimationFrame(() => textarea.current?.focus());
      setInput("");
      setPending([]);
      setError(null);
      setBusy(true);
      stick.current = true;
      setHomeCards([]);
      setMessages((m) => [
        ...m,
        { role: "user", text: message, citations: {}, attachments, cards: cards.length ? cards : undefined },
        { role: "assistant", text: "", citations: {}, parts: [] },
      ]);
      const patchLast = (fn: (m: UiMessage) => UiMessage) => setMessages((all) => [...all.slice(0, -1), fn(all[all.length - 1])]);
      const patchParts = (fn: (parts: Part[]) => Part[]) => patchLast((m) => ({ ...m, parts: fn(m.parts ?? []) }));
      const finishSteps = () =>
        patchParts((parts) => parts.map((p) => (p.kind === "step" && p.step.status === "running" ? { kind: "step", step: { ...p.step, status: "done", endedAt: Date.now() } } : p)));
      // Voice replies: speak each sentence as soon as it has streamed in.
      // (Turning voice replies off mid-reply stops the rest too.)
      const speaker = voiceRef.current
        ? sentenceFeeder((sentence) => {
            if (voiceRef.current) tts.enqueue(sentence);
          })
        : null;
      try {
        await api.chat(
          message,
          convRef.current,
          (event) => {
            switch (event.type) {
              case "conversation":
                if (convRef.current !== event.data.id) {
                  convRef.current = event.data.id;
                  setConversationId(event.data.id);
                  adoptConversation(event.data.id);
                  reloadConversations();
                }
                break;
              case "route":
                setLastRoute(event.data);
                patchLast((m) => ({ ...m, route: event.data }));
                break;
              case "text":
                speaker?.push(event.data.text);
                patchLast((m) => {
                  const parts = [...(m.parts ?? [])];
                  const last = parts[parts.length - 1];
                  if (last?.kind === "text") parts[parts.length - 1] = { kind: "text", text: last.text + event.data.text };
                  else parts.push({ kind: "text", text: event.data.text });
                  return { ...m, text: m.text + event.data.text, parts };
                });
                break;
              case "tool_start":
                patchParts((parts) => [...parts, { kind: "step", step: { key: newKey(), tool: event.data.name, status: "running", startedAt: Date.now() } }]);
                break;
              case "tool_end":
                patchParts((parts) => {
                  for (let i = parts.length - 1; i >= 0; i--) {
                    const p = parts[i];
                    if (p.kind === "step" && p.step.tool === event.data.name && p.step.status === "running") {
                      const next = [...parts];
                      next[i] = { kind: "step", step: { ...p.step, status: "done", endedAt: Date.now() } };
                      return next;
                    }
                  }
                  return parts;
                });
                break;
              case "memory": {
                const note: MemoryNote = event.data;
                patchParts((parts) => {
                  // Several notes from one call collect on the same step.
                  for (let i = parts.length - 1; i >= 0; i--) {
                    const p = parts[i];
                    if (p.kind === "text") break;
                    if (p.step.tool && MEMORY_TOOLS.has(p.step.tool) && p.step.status === "running") {
                      const next = [...parts];
                      next[i] = { kind: "step", step: { ...p.step, memory: [...(p.step.memory ?? []), note] } };
                      return next;
                    }
                  }
                  return attach(parts, MEMORY_TOOLS, (s) => !!s.memory, { memory: [note] });
                });
                break;
              }
              case "task":
                setTasks((t) => ({ ...t, [event.data.id]: event.data }));
                patchParts((parts) =>
                  parts.some((p) => p.kind === "step" && p.step.taskId === event.data.id)
                    ? parts
                    : attach(parts, TASK_TOOLS, (s) => !!s.taskId, { taskId: event.data.id }),
                );
                break;
              case "document":
                patchParts((parts) => attach(parts, DOCUMENT_TOOLS, (s) => !!s.document, { document: event.data }));
                break;
              case "approval": {
                const card: ApprovalCard = event.data;
                patchParts((parts) => attach(parts, APPROVAL_TOOLS, (s) => !!s.approval, { approval: card }));
                break;
              }
              case "done":
                finishSteps();
                patchLast((m) => ({ ...m, citations: event.data.citations as Record<string, Citation> }));
                break;
              case "error":
                setError(event.data.message);
                break;
            }
          },
          documentIds,
          clientId.current || undefined,
          model,
          cards,
        );
        speaker?.flush();
      } catch (err) {
        setMessages((all) => {
          const last = all[all.length - 1];
          return last?.role === "assistant" && !last.text && !last.parts?.length ? all.slice(0, -1) : all;
        });
        if (err instanceof ApiError && err.status === 401) {
          if (inDesktopApp()) desktopAction("reauth");
          else router.replace("/login");
        } else if (err instanceof ApiError && err.status === 503)
          setError(typeof err.detail === "string" && err.detail ? err.detail : "No AI model is set up for you. Ask an administrator, or add your key in Settings → AI model.");
        else if (err instanceof ApiError && err.status === 429) setError("You're going fast. Give me a moment and try again.");
        else if (err instanceof ApiError && err.status === 403) setError("Your session needs refreshing. Reload the page and try again.");
        else setError("Connection lost. Please try again.");
      } finally {
        finishSteps();
        setBusy(false);
        reloadConversations();
        reloadBriefing();
        reloadUsage();
      }
    },
    [busy, pending, router, tts, adoptConversation, reloadConversations, reloadBriefing, reloadUsage, model, homeCards],
  );

  const onVoice = useCallback(
    (text: string) => {
      // Speaking implies a voice conversation: answer aloud too.
      voiceRef.current = true;
      setVoiceReplies(true);
      try {
        localStorage.setItem(VOICE_KEY, "1");
      } catch {
        /* storage unavailable */
      }
      send(text);
    },
    [send],
  );
  // The browser's own speech recognition where it works; otherwise (the desktop app, Firefox, a
  // web view without a speech service) a clip transcribed privately on the server.
  const browserStt = useSpeechInput(onVoice);
  const serverStt = useServerSpeechInput(onVoice);
  const viaServer = !browserStt.supported || browserStt.unavailable;
  const stt = viaServer ? serverStt : browserStt;
  const wake = useWakeWord({ enabled: handsFree && !viaServer, paused: busy || tts.speaking || stt.listening, onCommand: onVoice });
  const voiceError = (viaServer ? serverStt.error : null) ?? browserStt.error ?? (handsFree ? wake.error : null);

  const toggleHandsFree = () => {
    const next = !handsFree;
    setHandsFree(next);
    try {
      localStorage.setItem(HANDS_FREE_KEY, next ? "1" : "0");
    } catch {
      /* storage unavailable */
    }
  };

  // "Continue where you left off": the most recent conversation, from any device.
  const [recent, setRecent] = useState<{ id: string; title: string | null; updated_at: string } | null>(null);
  useEffect(() => {
    const c = ws.conversations?.[0];
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setRecent(c && Date.now() - Date.parse(c.updated_at) < CONTINUE_WITHIN_MS ? c : null);
  }, [ws.conversations]);

  const toggleVoice = () => {
    const next = !voiceReplies;
    setVoiceReplies(next);
    voiceRef.current = next;
    if (!next) tts.cancel();
    try {
      localStorage.setItem(VOICE_KEY, next ? "1" : "0");
    } catch {
      /* storage unavailable */
    }
  };

  const orbState: OrbState = stt.listening || wake.armed ? "listening" : busy ? "thinking" : tts.speaking ? "speaking" : "idle";
  const sit = briefing?.situation;
  const online = useMemo(() => sit?.devices.filter((d) => d.online) ?? [], [sit]);
  const firstName = (me.display_name ?? me.email).split(/[\s@]/)[0];

  const suggestions = useMemo(() => {
    const s: string[] = [];
    if (online[0]) s.push(`On my ${online[0].name}: organise my Downloads folder by file type`);
    s.push(briefing && briefing.memory_count > 0 ? "What do you know about me so far?" : "Let me tell you about myself and how I work");
    s.push("Help me plan my week around my top three priorities");
    s.push("Draft a crisp project update for my leadership team");
    if (!online[0]) s.push("Research the latest trends in my industry and write a one-page brief");
    // The home cards (brief, commitments, to-do, planner) lead; two other ideas are enough.
    return s.slice(0, 2);
  }, [online, briefing]);

  const empty = messages.length === 0 && !loadingConv;
  const inlineApprovals = ws.approvals.filter(
    (a) => a.conversation_id && a.conversation_id === conversationId && !messages.some((m) => m.parts?.some((p) => p.kind === "step" && p.step.approval?.id === a.id)),
  );
  const canSend = !busy && !stt.listening && !pending.some((p) => p.status === "uploading") && (!!input.trim() || pending.some((p) => p.status === "ready") || (empty && homeCards.length > 0));
  // Which model answered the last message (no cost or tier jargon; admins see usage in the console).
  const answeredBy = lastRoute?.model ? (models.find((m) => m.id === lastRoute.model)?.label ?? lastRoute.model) : null;
  const onEndpoint = provider?.kind === "endpoint";
  // For an endpoint the route's `model` is the endpoint's name: show it as it is.
  const footer = answeredBy ? `Answered by ${onEndpoint ? answeredBy : answeredBy.replace(/^Claude /, "")}` : "";

  const composer = (
    <div className="w-full">
      {voiceError && <p className="mb-2 text-[13px] text-amber-700">{voiceError}</p>}
      {provider && !provider.available && (
        <p className="mb-2 text-[13px] text-amber-700">
          No AI model is set up for you — ask an admin or add your key in{" "}
          <Link href="/app/settings#ai-model" className="underline underline-offset-2 hover:text-amber-900">
            Settings → AI model
          </Link>
          .
        </p>
      )}
      <input
        ref={fileInput}
        type="file"
        multiple
        accept={ACCEPT}
        hidden
        onChange={(e) => {
          if (e.target.files) attachFiles(e.target.files);
          e.target.value = "";
        }}
      />
      <form
        onSubmit={(e) => {
          e.preventDefault();
          send(input);
        }}
        onPaste={(e) => {
          if (e.clipboardData.files.length) {
            e.preventDefault();
            attachFiles(e.clipboardData.files);
          }
        }}
        className={`rounded-[20px] border bg-white shadow-sm transition focus-within:border-line-strong focus-within:shadow-sm ${
          stt.listening ? "border-glow-500/60 ring-3 ring-glow-400/15" : dragging ? "border-brand-300 ring-3 ring-brand-500/10" : "border-line"
        }`}
      >
        {pending.length > 0 && (
          <div className="flex flex-wrap gap-1.5 px-3 pt-3">
            {pending.map((p) => (
              <span
                key={p.key}
                className={`inline-flex max-w-[16rem] items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[12.5px] ${
                  p.status === "error" ? "border-rose-200 bg-rose-50 text-rose-800" : "border-line bg-slate-50 text-slate-700"
                }`}
                title={p.error}
              >
                {p.status === "uploading" ? (
                  <span className="h-3 w-3 shrink-0 animate-spin rounded-full border-2 border-slate-400 border-t-transparent" aria-label="Uploading" />
                ) : (
                  <IconLibrary className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                )}
                <span className="truncate">{p.status === "error" ? `${p.name}: ${p.error}` : p.name}</span>
                <button type="button" onClick={() => setPending((all) => all.filter((x) => x.key !== p.key))} aria-label={`Remove ${p.name}`} className="rounded text-slate-400 hover:text-slate-800">
                  <IconX className="h-3.5 w-3.5" />
                </button>
              </span>
            ))}
          </div>
        )}
        <div className="flex items-end gap-1 p-2">
          <Menu
            label="Attach files"
            direction="up"
            className="relative shrink-0"
            menuClassName="w-60"
            triggerClassName="flex h-9 w-9 items-center justify-center rounded-full text-slate-500 transition hover:bg-black/[0.05] hover:text-slate-800 aria-expanded:bg-black/[0.05]"
            trigger={<IconPlus className="h-5 w-5" />}
            items={[
              { label: "Upload from this computer", icon: <IconUpload className="h-4 w-4" />, disabled: busy, onSelect: () => fileInput.current?.click() },
              { label: "Choose from Library", icon: <IconLibrary className="h-4 w-4" />, disabled: busy, onSelect: () => setPicker(true) },
            ]}
          />
          <textarea
            ref={textarea}
            value={stt.listening ? stt.interim : input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                send(input);
              }
            }}
            rows={1}
            maxLength={4000}
            readOnly={stt.listening}
            placeholder={stt.listening ? "Listening…" : homeCards.length && empty ? "Ask about the selected cards, or press Enter…" : "Message Chief of Staff…"}
            aria-label="Message Chief of Staff"
            className="max-h-52 min-h-9 flex-1 resize-none bg-transparent px-1.5 py-[7px] text-[15px] leading-[22px] text-slate-900 placeholder:text-slate-400 focus:outline-none [field-sizing:content] focus-visible:outline-none"
          />
          {stt.supported && (
            <button
              type="button"
              onClick={stt.listening ? stt.stop : stt.start}
              disabled={busy}
              aria-label={stt.listening ? "Stop listening" : "Voice input"}
              title={stt.listening ? "Stop" : viaServer ? "Speak (transcribed privately on your server)" : "Speak (uses your browser's speech recognition)"}
              className={`relative flex h-9 w-9 shrink-0 items-center justify-center rounded-full transition disabled:opacity-40 ${
                stt.listening ? "bg-glow-400/15 text-sky-700" : "text-slate-500 hover:bg-black/[0.05] hover:text-slate-800"
              }`}
            >
              {stt.listening && <span className="absolute inset-0 animate-ping rounded-full bg-glow-400/20" />}
              {stt.listening ? <IconStop className="h-[18px] w-[18px]" /> : <IconMic className="h-[18px] w-[18px]" />}
            </button>
          )}
          {models.length > 0 && !onEndpoint && (
            <select
              value={model}
              onChange={(e) => chooseModel(e.target.value)}
              aria-label="Model"
              title="Model for your next messages"
              className="h-9 shrink-0 cursor-pointer appearance-none rounded-md bg-transparent px-2 text-[13px] text-slate-600 hover:bg-black/[0.05] hover:text-slate-900 focus:outline-none focus-visible:ring-2 focus-visible:ring-slate-400"
            >
              <option value="auto">Auto</option>
              {models.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label.replace(/^Claude /, "")}
                </option>
              ))}
            </select>
          )}
          <button
            type="submit"
            disabled={!canSend}
            aria-label="Send"
            className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-slate-900 text-white transition hover:bg-slate-700 disabled:bg-slate-200 disabled:text-slate-400"
          >
            {busy ? <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-slate-400 border-t-transparent" aria-label="Working" /> : <IconArrowUp className="h-[18px] w-[18px]" />}
          </button>
        </div>
      </form>
      <div className="mt-2 flex min-h-5 items-center justify-center gap-3 px-1 text-[12px] text-slate-400">
        {footer && (
          <span title={lastRoute?.model ? `Answered by ${lastRoute.model}` : undefined} aria-live="polite">
            {footer}
          </span>
        )}
        {tts.supported && (
          <button
            type="button"
            onClick={toggleVoice}
            aria-pressed={voiceReplies}
            className={`inline-flex items-center gap-1 rounded-md px-1 transition hover:text-slate-700 ${voiceReplies ? "text-slate-600" : ""}`}
          >
            {voiceReplies ? <IconSpeaker className="h-3.5 w-3.5" /> : <IconSpeakerOff className="h-3.5 w-3.5" />}
            Voice replies {voiceReplies ? "on" : "off"}
          </button>
        )}
        {wake.supported && !viaServer && (
          <button
            type="button"
            onClick={toggleHandsFree}
            aria-pressed={handsFree}
            title="Listen for “Hey COS” while this page is open, then do what you say. Your browser's speech service hears the microphone while this is on (in Chrome, that is Google's)."
            className={`inline-flex items-center gap-1 rounded-md px-1 transition hover:text-slate-700 ${handsFree ? "text-slate-600" : ""}`}
          >
            <IconMic className="h-3.5 w-3.5" />
            {handsFree ? (wake.armed ? "Listening…" : wake.listening ? "Say “Hey COS”" : "Hands-free on") : "Hands-free off"}
          </button>
        )}
      </div>
    </div>
  );

  return (
    <section
      className="relative flex min-h-0 flex-1 flex-col"
      aria-label="Conversation"
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes("Files")) {
          e.preventDefault();
          setDragging(true);
        }
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node)) setDragging(false);
      }}
      onDrop={(e) => {
        if (e.dataTransfer.files.length) {
          e.preventDefault();
          attachFiles(e.dataTransfer.files);
        }
        setDragging(false);
      }}
    >
      {picker && (
        <LibraryPicker
          attached={pending.flatMap((p) => (p.doc ? [p.doc.id] : []))}
          onClose={() => setPicker(false)}
          onAttach={(docs) => {
            setPicker(false);
            setPending((all) => [
              ...all,
              ...docs.filter((d) => !all.some((p) => p.doc?.id === d.id)).map((d) => ({ key: d.id, name: d.filename, status: "ready" as const, doc: d })),
            ]);
            // After the picker has handed focus back, move it on to the message box.
            requestAnimationFrame(() => textarea.current?.focus());
          }}
        />
      )}
      {dragging && (
        <div className="pointer-events-none absolute inset-3 z-20 flex animate-fade-in items-center justify-center rounded-lg border-2 border-dashed border-brand-300 bg-brand-50/70 text-sm font-medium text-brand-800">
          Drop files to attach them
        </div>
      )}

      {empty ? (
        <div className="min-h-0 flex-1 overflow-y-auto px-4">
          <div className="mx-auto flex min-h-full w-full max-w-[740px] flex-col justify-center py-8">
            <div className="flex items-center gap-3">
              <Orb state={orbState} size={30} />
              <h1 className="text-[26px] font-medium tracking-tight text-slate-900 sm:text-[30px]">{briefing?.greeting ?? `Hello, ${firstName}`}</h1>
            </div>
            <p className="mt-1.5 pl-[42px] text-[15px] text-slate-500" style={{ animationDelay: "40ms" }}>
              {stt.listening || wake.armed ? "I'm listening…" : "What should we work on?"}
            </p>
            {error && (
              <div role="alert" className="mt-4 rounded-md border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">
                {error}
              </div>
            )}
            <div className="mt-6" style={{ animationDelay: "80ms" }}>
              {composer}
            </div>
            <HomeCards selected={homeCards} onChange={setHomeCards} onAsk={(q) => send(q)} busy={busy} />
            <div className="mt-4 flex flex-wrap gap-2" style={{ animationDelay: "120ms" }}>
              {recent && recent.id !== conversationId && (
                <button
                  onClick={() => selectConversation(recent.id)}
                  disabled={busy}
                  title="Pick up the conversation you had last, on any of your devices"
                  className="max-w-full truncate rounded-full border border-brand-200 bg-brand-50 px-3.5 py-1.5 text-left text-[13px] text-brand-800 transition hover:border-brand-300 hover:bg-brand-100"
                >
                  Continue “{recent.title || "your last conversation"}”
                </button>
              )}
              {suggestions.map((s) => (
                <button
                  key={s}
                  onClick={() => send(s)}
                  disabled={busy}
                  className="max-w-full truncate rounded-full border border-line bg-white px-3.5 py-1.5 text-left text-[13px] text-slate-600 transition hover:border-line-strong hover:bg-slate-50 hover:text-slate-900"
                >
                  {s}
                </button>
              ))}
            </div>
            {briefing && briefing.attention.length > 0 && (
              <div className="mt-8" style={{ animationDelay: "160ms" }}>
                <h2 className="mb-2 text-[13px] font-medium text-slate-500">Needs your attention</h2>
                <ul className="divide-y divide-line overflow-hidden rounded-md border border-line bg-white">
                  {briefing.attention.slice(0, 4).map((a, i) => (
                    <li key={`${a.title}-${i}`}>
                      <Link href={a.link} className="group flex items-center gap-3 px-3.5 py-2.5 transition hover:bg-slate-50">
                        <span className={`h-2 w-2 shrink-0 rounded-full ${TONE_DOT[a.tone]}`} aria-hidden="true" />
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-[14px] text-slate-800">{a.title}</span>
                          {a.detail && <span className="block truncate text-[12.5px] text-slate-500">{a.detail}</span>}
                        </span>
                        <IconChevronRight className="h-4 w-4 shrink-0 text-slate-300 transition group-hover:text-slate-500" />
                      </Link>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </div>
      ) : (
        <>
          <div
            ref={scroller}
            className="min-h-0 flex-1 overflow-y-auto px-4"
            onScroll={(e) => {
              const el = e.currentTarget;
              stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
            }}
          >
            <div className="mx-auto w-full max-w-[740px] space-y-6 pt-4 pb-8">
              {loadingConv && (
                <div className="flex items-center gap-2 py-6 text-[14px] text-slate-400" role="status">
                  <Orb size={14} state="thinking" /> Loading conversation…
                </div>
              )}
              {messages.map((m, i) => {
                const lastMsg = i === messages.length - 1;
                if (m.role === "user")
                  return (
                    <div key={i} className="flex justify-end">
                      <div className="flex max-w-[85%] flex-col items-end gap-1.5">
                        {m.attachments && m.attachments.length > 0 && (
                          <div className="flex flex-wrap justify-end gap-1.5">
                            {m.attachments.map((a) => (
                              <a
                                key={a.id}
                                href={api.documentFileUrl(a.id)}
                                className="inline-flex max-w-[16rem] items-center gap-1.5 rounded-lg border border-line bg-white px-2.5 py-1 text-[12.5px] text-slate-700 hover:border-line-strong"
                              >
                                <IconLibrary className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                                <span className="truncate">{a.filename}</span>
                              </a>
                            ))}
                          </div>
                        )}
                        {m.cards && m.cards.length > 0 && (
                          <div className="flex flex-wrap justify-end gap-1.5" aria-label="Asked about">
                            {m.cards.map((k) => (
                              <span key={k} className="rounded-full border border-brand-200 bg-brand-50 px-2.5 py-0.5 text-[12px] text-brand-800">
                                {CARD_TITLES[k]}
                              </span>
                            ))}
                          </div>
                        )}
                        <div className="rounded-[18px] bg-[#efeeea] px-4 py-2.5 text-[15px] leading-relaxed whitespace-pre-wrap text-slate-900 [overflow-wrap:anywhere]">{m.text}</div>
                      </div>
                    </div>
                  );
                const parts: Part[] = m.parts ?? (m.text ? [{ kind: "text", text: m.text }] : []);
                const tail = parts[parts.length - 1];
                const thinking = lastMsg && busy && (!tail || (tail.kind === "step" && tail.step.status === "done"));
                return (
                  <div key={i} className={` ${m.kind === "notice" ? "rounded-md border-l-2 border-brand-300 bg-white py-2.5 pr-3 pl-4" : ""}`}>
                    {m.kind === "notice" && <div className="mb-0.5 text-[12px] font-medium text-brand-700">Update</div>}
                    {parts.map((p, k) =>
                      p.kind === "text" ? (
                        <Markdown key={k} text={p.text} citations={m.citations} />
                      ) : (
                        <div key={p.step.key} className="my-1.5">
                          <ActivityLine step={p.step} task={p.step.taskId ? tasks[p.step.taskId] : undefined} />
                          {p.step.taskId && tasks[p.step.taskId] && <TaskCard task={tasks[p.step.taskId]} />}
                          {p.step.document && <DocumentCard d={p.step.document} />}
                          {p.step.approval && <ApprovalNotice a={p.step.approval} decided={decisions[p.step.approval.id]} onDecide={decide} editable />}
                        </div>
                      ),
                    )}
                    {thinking && (
                      <div className="my-1.5 flex items-center gap-2 text-[14px]" role="status">
                        <Orb size={14} state="thinking" />
                        <Shimmer>Thinking…</Shimmer>
                      </div>
                    )}
                    {m.text && !(lastMsg && busy) && m.kind !== "notice" && (
                      <div className="-ml-1.5 mt-1 flex items-center gap-1">
                        <CopyButton text={m.text} />
                        {tts.supported && (
                          <button
                            onClick={() => tts.speak(m.text)}
                            aria-label="Read aloud"
                            title="Read aloud"
                            className="flex h-7 items-center rounded-md px-1.5 text-slate-400 transition hover:bg-black/[0.04] hover:text-slate-700"
                          >
                            <IconSpeaker className="h-3.5 w-3.5" />
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
              {inlineApprovals.map((a) => (
                <div key={a.id} className="">
                  <ApprovalNotice a={a} decided={decisions[a.id]} onDecide={decide} editable />
                </div>
              ))}
              {error && (
                <div role="alert" className="rounded-md border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">
                  {error}
                </div>
              )}
              <div ref={bottom} />
            </div>
          </div>
          <div className="px-4 pt-1 pb-3 sm:pb-4">
            <div className="mx-auto w-full max-w-[760px]">{composer}</div>
          </div>
        </>
      )}
    </section>
  );
}
