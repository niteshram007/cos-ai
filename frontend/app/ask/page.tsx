"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Authed } from "@/components/Authed";
import { Markdown } from "@/components/Markdown";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { api, ApiError, type ApprovalCard, type ChatMessage, type Citation } from "@/lib/api";

const SUGGESTIONS = [
  "What's on my calendar today, and what should I prepare?",
  "Which emails from this week still need my reply?",
  "Summarise my recent conversations with our top customer.",
];

const TOOL_LABELS: Record<string, string> = {
  search_memory: "Searching mail and calendar",
  get_item: "Reading a message",
  get_thread: "Reading the thread",
  get_calendar: "Checking the calendar",
  recent_emails: "Checking the inbox",
  find_person: "Looking up people",
  get_meeting: "Reading the meeting",
  draft_email: "Drafting an email",
  send_email: "Preparing an email",
  respond_to_invite: "Preparing a response",
  schedule_meeting: "Preparing a meeting",
  post_teams_message: "Preparing a Teams message",
  find_meeting_times: "Finding free times",
};

type UiMessage = ChatMessage & { approvals?: ApprovalCard[] };

function ApprovalNotice({ a }: { a: ApprovalCard }) {
  return (
    <div className="mt-2 rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
      <div className="font-medium">Waiting for your approval: {a.summary}</div>
      {a.warnings.map((w) => (
        <div key={w} className="text-xs">
          ⚠ {w}
        </div>
      ))}
      <Link href="/approvals" className="mt-1 inline-block text-xs font-medium underline">
        Review in Approvals →
      </Link>
    </div>
  );
}

type Conversation = { id: string; title: string | null; updated_at: string };

function Ask() {
  const router = useRouter();
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  const loadConversations = useCallback(
    () => api.conversations().then((r) => setConversations(r.conversations)).catch(() => undefined),
    [],
  );
  useEffect(() => {
    loadConversations();
  }, [loadConversations]);
  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, status]);

  const open = async (id: string) => {
    if (busy) return;
    const conv = await api.conversation(id);
    setConversationId(conv.id);
    setMessages(conv.messages);
    setError(null);
  };

  const newChat = () => {
    if (busy) return;
    setConversationId(null);
    setMessages([]);
    setError(null);
  };

  const send = async (text: string) => {
    const message = text.trim();
    if (!message || busy) return;
    setInput("");
    setError(null);
    setBusy(true);
    setMessages((m) => [
      ...m,
      { role: "user", text: message, citations: {} },
      { role: "assistant", text: "", citations: {} },
    ]);
    const patchLast = (fn: (m: UiMessage) => UiMessage) =>
      setMessages((all) => [...all.slice(0, -1), fn(all[all.length - 1])]);

    try {
      await api.chat(message, conversationId, (event) => {
        switch (event.type) {
          case "conversation":
            setConversationId(event.data.id);
            break;
          case "text":
            setStatus(null);
            patchLast((m) => ({ ...m, text: m.text + event.data.text }));
            break;
          case "tool_start":
            setStatus(TOOL_LABELS[event.data.name] ?? "Working");
            break;
          case "done":
            patchLast((m) => ({ ...m, citations: event.data.citations as Record<string, Citation> }));
            break;
          case "approval":
            patchLast((m) => ({ ...m, approvals: [...(m.approvals ?? []), event.data] }));
            break;
          case "error":
            setError(event.data.message);
            break;
        }
      });
    } catch (err) {
      // Drop the empty reply placeholder; keep any partial answer that already streamed.
      setMessages((all) => {
        const last = all[all.length - 1];
        return last?.role === "assistant" && !last.text && !last.approvals?.length ? all.slice(0, -1) : all;
      });
      if (err instanceof ApiError && err.status === 401) {
        router.replace("/login");
      } else if (err instanceof ApiError && err.status === 503) {
        setError("The assistant isn't available: the AI service is not configured on the server.");
      } else if (err instanceof ApiError && err.status === 403) {
        setError("Your session needs refreshing. Reload the page and try again.");
      } else {
        setError("Connection lost. Please try again.");
      }
    } finally {
      setBusy(false);
      setStatus(null);
      loadConversations();
    }
  };

  return (
    <div className="flex h-[calc(100dvh-11rem)] gap-6 md:h-[calc(100vh-6rem)]">
      <aside className="hidden w-56 shrink-0 flex-col lg:flex">
        <button
          onClick={newChat}
          className="mb-3 rounded-md border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-900"
        >
          New chat
        </button>
        <ul className="space-y-1 overflow-y-auto text-sm">
          {conversations.map((c) => (
            <li key={c.id}>
              <button
                onClick={() => open(c.id)}
                className={`w-full truncate rounded px-2 py-1.5 text-left hover:bg-slate-100 dark:hover:bg-slate-900 ${c.id === conversationId ? "bg-slate-100 font-medium dark:bg-slate-900" : ""}`}
              >
                {c.title ?? "Untitled"}
              </button>
            </li>
          ))}
        </ul>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex-1 overflow-y-auto pr-1">
          {messages.length === 0 ? (
            <div className="mx-auto mt-12 max-w-lg text-center">
              <h1 className="text-xl font-semibold">Ask your Chief of Staff</h1>
              <p className="mt-1 text-sm text-slate-500">
                Answers come from your Outlook mail and calendar, with links to the sources.
              </p>
              <div className="mt-6 grid gap-2">
                {SUGGESTIONS.map((s) => (
                  <button
                    key={s}
                    onClick={() => send(s)}
                    className="rounded-lg border border-slate-200 bg-white px-4 py-2.5 text-left text-sm hover:border-brand-600 dark:border-slate-800 dark:bg-slate-900"
                  >
                    {s}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="mx-auto max-w-3xl space-y-4 pb-4">
              {messages.map((m, i) =>
                m.role === "user" ? (
                  <div key={i} className="ml-auto max-w-[85%] rounded-2xl bg-brand-600 px-4 py-2 text-sm text-white">
                    {m.text}
                  </div>
                ) : (
                  <div
                    key={i}
                    className="max-w-[95%] rounded-2xl border border-slate-200 bg-white px-4 py-2 dark:border-slate-800 dark:bg-slate-900"
                  >
                    {m.text ? (
                      <Markdown text={m.text} citations={m.citations} />
                    ) : (
                      !m.approvals?.length && <span className="text-sm text-slate-400">…</span>
                    )}
                    {m.approvals?.map((a) => (
                      <ApprovalNotice key={a.id} a={a} />
                    ))}
                  </div>
                ),
              )}
              {status && <div className="animate-pulse text-xs text-slate-500">{status}…</div>}
              {error && (
                <div role="alert" className="rounded-md bg-rose-50 p-3 text-sm text-rose-800">
                  {error}
                </div>
              )}
              <div ref={bottom} />
            </div>
          )}
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            send(input);
          }}
          className="mx-auto mt-3 flex w-full max-w-3xl gap-2"
        >
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send(input);
              }
            }}
            rows={2}
            maxLength={4000}
            placeholder="Ask about your meetings, emails, people…"
            className="flex-1 resize-none rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm focus:border-brand-600 focus:outline-none dark:border-slate-700 dark:bg-slate-950"
          />
          <button
            type="submit"
            disabled={busy || !input.trim()}
            className="self-end rounded-xl bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50"
          >
            {busy ? "…" : "Send"}
          </button>
        </form>
      </div>
    </div>
  );
}

export default function AskPage() {
  return (
    <Authed>
      <Ask />
    </Authed>
  );
}
