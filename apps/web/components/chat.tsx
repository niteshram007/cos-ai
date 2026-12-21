"use client";

import Link from "next/link";
import { useEffect, useId, useState } from "react";
import { api, errorText, type ApprovalCard, type LibraryDocument, type Task } from "@cos/api-client";
import { Markdown } from "@cos/ui";
import { DocIcon, KIND_LABEL, fmtSize } from "@/components/docs";
import { StateBadge } from "@/components/tasks";
import { IconCheck, IconChevronRight, IconDownload, IconShield } from "@/components/icons";
import { Orb } from "@/components/Orb";

// --- Activity model -------------------------------------------------------------------------
export type MemoryNote = { action: "saved" | "updated" | "forgotten"; content: string };

/** One thing the agent did while answering: a tool call, optionally with what it produced. */
export type Step = {
  key: string;
  tool: string | null;
  status: "running" | "done";
  startedAt: number;
  endedAt?: number;
  memory?: MemoryNote[];
  document?: LibraryDocument;
  taskId?: string;
  approval?: ApprovalCard;
};

export type Part = { kind: "text"; text: string } | { kind: "step"; step: Step };

const TOOLS: Record<string, [running: string, done: string]> = {
  create_document: ["Writing the document", "Wrote a document"],
  web_search: ["Searching the web", "Searched the web"],
  web_fetch: ["Reading a web page", "Read a web page"],
  search_documents: ["Searching your library", "Searched your library"],
  read_document: ["Reading the document", "Read a document"],
  remember: ["Committing to memory", "Committed to memory"],
  update_memory: ["Updating memory", "Updated memory"],
  forget: ["Forgetting", "Forgot something"],
  start_task: ["Starting a task", "Started a task"],
  task_status: ["Checking on tasks", "Checked on tasks"],
  control_task: ["Adjusting a task", "Adjusted a task"],
  search_memory: ["Searching your data", "Searched your data"],
  get_item: ["Reading", "Read an item"],
  get_thread: ["Reading the thread", "Read the thread"],
  get_calendar: ["Checking the calendar", "Checked the calendar"],
  recent_emails: ["Checking the inbox", "Checked the inbox"],
  find_person: ["Looking up people", "Looked up people"],
  get_meeting: ["Reading the meeting", "Read the meeting"],
  draft_email: ["Drafting an email", "Drafted an email"],
  get_overview: ["Looking over your day", "Looked over your day"],
  check_availability: ["Checking Teams availability", "Checked Teams availability"],
  update_todo: ["Updating your to-do", "Updated your to-do"],
  send_email: ["Preparing an email", "Prepared an email"],
  respond_to_invite: ["Preparing a response", "Prepared a response"],
  schedule_meeting: ["Preparing a meeting", "Prepared a meeting"],
  post_teams_message: ["Preparing a Teams message", "Prepared a Teams message"],
  find_meeting_times: ["Finding free times", "Found free times"],
};

export const MEMORY_TOOLS = new Set(["remember", "update_memory", "forget"]);
export const DOCUMENT_TOOLS = new Set(["create_document"]);
export const TASK_TOOLS = new Set(["start_task"]);
export const APPROVAL_TOOLS = new Set(["send_email", "draft_email", "respond_to_invite", "schedule_meeting", "post_teams_message", "control_task"]);

const MEMORY_VERB: Record<MemoryNote["action"], string> = {
  saved: "Committed to memory",
  updated: "Updated memory",
  forgotten: "Forgot",
};

function stepLabel(s: Step, task?: Task): string {
  if (s.memory?.length) {
    const first = s.memory[0];
    return `${MEMORY_VERB[first.action]}: ${first.content}${s.memory.length > 1 ? ` (+${s.memory.length - 1})` : ""}`;
  }
  if (s.document) return `Created ${s.document.filename}`;
  if (s.taskId) return task ? `Started a task: ${task.title}` : "Started a task";
  const pair = s.tool ? TOOLS[s.tool] : undefined;
  if (s.status === "running") return `${pair?.[0] ?? "Working"}…`;
  if (s.approval) return `${pair?.[1] ?? "Prepared an action"}, waiting for your OK`;
  return pair?.[1] ?? (s.tool ? `Used ${s.tool.replace(/_/g, " ")}` : "Done");
}

export function Shimmer({ children }: { children: React.ReactNode }) {
  return (
    <span className="animate-shimmer bg-gradient-to-r from-slate-400 via-slate-800 to-slate-400 bg-[length:200%_100%] bg-clip-text text-transparent">
      {children}
    </span>
  );
}

/** A collapsible grey line for one step of agent activity. */
export function ActivityLine({ step, task }: { step: Step; task?: Task }) {
  const [open, setOpen] = useState(false);
  const label = stepLabel(step, task);
  if (step.status === "running")
    return (
      <div className="flex items-center gap-2 py-0.5 text-[14px]" role="status">
        <Orb size={14} state="thinking" />
        <Shimmer>{label}</Shimmer>
      </div>
    );
  const secs = step.endedAt ? Math.max(0.1, (step.endedAt - step.startedAt) / 1000) : null;
  return (
    <div className="py-0.5">
      <button
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="group flex max-w-full items-center gap-1 rounded-md text-left text-[14px] text-slate-500 transition-colors hover:text-slate-800"
      >
        <span className="truncate">{label}</span>
        <IconChevronRight className={`h-3.5 w-3.5 shrink-0 transition-transform duration-200 ${open ? "rotate-90" : ""}`} />
      </button>
      {open && (
        <div className="mt-1.5 mb-1 animate-fade-in space-y-1.5 border-l-2 border-line pl-3 text-[13px] text-slate-500">
          {step.memory?.map((m, i) => (
            <p key={i} className="text-slate-700">
              <span className="text-slate-500">{MEMORY_VERB[m.action]}:</span> {m.content}
            </p>
          ))}
          {step.memory && (
            <Link href="/app/memory" className="inline-block text-brand-700 hover:underline">
              Open Memory
            </Link>
          )}
          {step.document && (
            <p>
              {step.document.filename} · {fmtSize(step.document.size_bytes)} · saved to your{" "}
              <Link href="/app/library" className="text-brand-700 hover:underline">
                Library
              </Link>
            </p>
          )}
          {step.taskId && (
            <p>
              Task{task ? ` “${task.title}”` : ""} ·{" "}
              <Link href={`/app/tasks/${step.taskId}`} className="text-brand-700 hover:underline">
                open task
              </Link>
            </p>
          )}
          {step.approval && <p className="text-slate-700">{step.approval.summary}</p>}
          <p className="text-[12px] text-slate-400">
            {step.tool ? (
              <>
                Tool <code className="rounded bg-slate-100 px-1 py-px font-mono text-[11.5px] text-slate-600">{step.tool}</code>
              </>
            ) : (
              "Assistant step"
            )}
            {secs !== null && ` · ${secs < 10 ? secs.toFixed(1) : Math.round(secs)} s`}
          </p>
        </div>
      )}
    </div>
  );
}

// --- Rich cards ----------------------------------------------------------------------------
const LIVE_STATES = ["created", "planning", "ready", "running", "retry"];

export function TaskCard({ task }: { task: Task }) {
  const live = LIVE_STATES.includes(task.state);
  return (
    <Link href={`/app/tasks/${task.id}`} className="mt-1.5 mb-2 block rounded-md border border-line bg-white p-3 transition hover:border-line-strong hover:shadow-sm">
      <div className="flex items-center gap-2.5">
        <span
          className={`h-2 w-2 shrink-0 rounded-full ${live ? "animate-pulse bg-brand-500" : task.state === "completed" ? "bg-emerald-500" : ["failed", "rejected"].includes(task.state) ? "bg-rose-500" : "bg-amber-400"}`}
          aria-hidden="true"
        />
        <span className="min-w-0 flex-1 truncate text-sm font-medium text-slate-900">{task.title}</span>
        <StateBadge state={task.state} />
      </div>
      {task.state === "completed" && task.result?.summary && <p className="mt-1.5 line-clamp-2 pl-[18px] text-[13px] text-slate-600">{String(task.result.summary)}</p>}
      {task.error && <p className="mt-1.5 line-clamp-2 pl-[18px] text-[13px] text-rose-700">{task.error}</p>}
      <div className="mt-1.5 pl-[18px] text-[12px] text-slate-500">
        {task.usage.steps} step{task.usage.steps === 1 ? "" : "s"} · Open task ›
      </div>
    </Link>
  );
}

/** Inline preview of a document: images as pictures, everything else as its text in Markdown. */
function DocumentPreview({ d }: { d: LibraryDocument }) {
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (d.kind === "image") return;
    let live = true;
    api
      .document(d.id, true)
      .then((full) => live && setText(full.text ?? ""))
      .catch((err) => live && setError(errorText(err, "Couldn't load the preview.")));
    return () => {
      live = false;
    };
  }, [d.id, d.kind]);

  if (d.kind === "image")
    return (
      // eslint-disable-next-line @next/next/no-img-element -- a same-origin file from the library, sized by its container
      <img src={api.documentFileUrl(d.id)} alt={d.filename} className="max-h-[480px] w-auto max-w-full rounded-lg border border-line bg-slate-50 object-contain" />
    );
  if (error) return <p className="text-[13px] text-rose-700">{error}</p>;
  if (text === null)
    return (
      <p className="flex items-center gap-2 text-[13px] text-slate-500" role="status">
        <span className="h-3 w-3 animate-spin rounded-full border-2 border-slate-300 border-t-slate-600" aria-hidden="true" /> Loading preview…
      </p>
    );
  if (!text.trim()) return <p className="text-[13px] text-slate-500">No text could be read from this file. Download it to open it.</p>;
  return (
    <div className="max-h-[480px] overflow-y-auto rounded-lg border border-line bg-[#fdfcfb] px-4 py-2">
      <Markdown text={text} citations={{}} />
    </div>
  );
}

export function DocumentCard({ d }: { d: LibraryDocument }) {
  const [open, setOpen] = useState(false);
  const previewId = useId();
  return (
    <div className={`mt-1.5 mb-2 rounded-md border border-line bg-white transition ${open ? "max-w-full" : "max-w-md"}`}>
      <div className="flex items-center gap-3 p-3">
        <DocIcon kind={d.kind} />
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-medium text-slate-900" title={d.filename}>
            {d.filename}
          </div>
          <div className="text-[12px] text-slate-500">
            {KIND_LABEL[d.kind] ?? "File"} · {fmtSize(d.size_bytes)} · Saved to your Library
          </div>
        </div>
        <button
          onClick={() => setOpen((o) => !o)}
          aria-expanded={open}
          aria-controls={previewId}
          className="shrink-0 rounded-lg border border-line px-2.5 py-1.5 text-[13px] text-slate-700 transition hover:border-line-strong hover:bg-slate-50"
        >
          {open ? "Hide" : "Preview"}
        </button>
        <a
          href={api.documentFileUrl(d.id)}
          aria-label={`Download ${d.filename}`}
          title="Download"
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-slate-500 transition hover:bg-black/[0.05] hover:text-slate-800"
        >
          <IconDownload className="h-4 w-4" />
        </a>
      </div>
      {open && (
        <div id={previewId} className="animate-fade-in border-t border-line p-3">
          <DocumentPreview d={d} />
        </div>
      )}
    </div>
  );
}

export type Decision = "approved" | "rejected" | "error";

const MAIL_TOOLS = new Set(["send_email", "draft_email"]);
const list = (v: unknown): string[] => (Array.isArray(v) ? v.map(String) : []);
const splitAddresses = (v: string) =>
  v
    .split(/[,;\s]+/)
    .map((x) => x.trim())
    .filter(Boolean);
const field = "w-full rounded-md border border-amber-200 bg-white px-2 py-1 text-[13px] text-slate-900 focus:border-brand-400 focus:outline-none";

/** What the action will send: recipients and text, so the person can check it before saying OK. */
function ActionPreview({ tool, payload }: { tool: string; payload: Record<string, unknown> }) {
  if (MAIL_TOOLS.has(tool)) {
    const to = list(payload.to);
    const cc = list(payload.cc);
    return (
      <dl className="mt-2 space-y-0.5 rounded-md border border-amber-200/70 bg-white/70 p-2.5 text-[13px] text-slate-800">
        {payload.reply_to_id ? <div className="text-[12px] font-medium text-slate-600">Reply in the same email thread</div> : null}
        <div className="flex gap-2">
          <dt className="w-12 shrink-0 text-slate-500">To</dt>
          <dd className="min-w-0 break-words">{to.join(", ") || "—"}</dd>
        </div>
        {cc.length > 0 && (
          <div className="flex gap-2">
            <dt className="w-12 shrink-0 text-slate-500">Cc</dt>
            <dd className="min-w-0 break-words">{cc.join(", ")}</dd>
          </div>
        )}
        {payload.subject ? (
          <div className="flex gap-2">
            <dt className="w-12 shrink-0 text-slate-500">Subject</dt>
            <dd className="min-w-0 break-words">{String(payload.subject)}</dd>
          </div>
        ) : null}
        <dd className="mt-1.5 max-h-56 overflow-y-auto border-t border-amber-100 pt-1.5 whitespace-pre-wrap text-slate-900">{String(payload.body ?? "")}</dd>
      </dl>
    );
  }
  if (tool === "post_teams_message")
    return (
      <div className="mt-2 rounded-md border border-amber-200/70 bg-white/70 p-2.5 text-[13px] text-slate-800">
        <div className="text-[12px] text-slate-500">{payload.to ? `Teams message to ${String(payload.to)}` : "Teams message in your chat"}</div>
        <div className="mt-1 max-h-56 overflow-y-auto whitespace-pre-wrap text-slate-900">{String(payload.text ?? "")}</div>
      </div>
    );
  return null;
}

/** Edits to an email or Teams message before sending. */
function ActionEditor({ tool, payload, onChange }: { tool: string; payload: Record<string, unknown>; onChange: (p: Record<string, unknown>) => void }) {
  const id = useId();
  if (tool === "post_teams_message")
    return (
      <div className="mt-2">
        <label htmlFor={`${id}-text`} className="text-[12px] text-slate-600">
          Message
        </label>
        <textarea id={`${id}-text`} rows={5} maxLength={4000} value={String(payload.text ?? "")} onChange={(e) => onChange({ ...payload, text: e.target.value })} className={field} />
      </div>
    );
  return (
    <div className="mt-2 space-y-1.5">
      <label className="block text-[12px] text-slate-600">
        To
        <input value={list(payload.to).join(", ")} onChange={(e) => onChange({ ...payload, to: splitAddresses(e.target.value) })} className={field} />
      </label>
      <label className="block text-[12px] text-slate-600">
        Cc
        <input value={list(payload.cc).join(", ")} onChange={(e) => onChange({ ...payload, cc: splitAddresses(e.target.value) })} className={field} />
      </label>
      {!payload.reply_to_id && (
        <label className="block text-[12px] text-slate-600">
          Subject
          <input value={String(payload.subject ?? "")} maxLength={300} onChange={(e) => onChange({ ...payload, subject: e.target.value })} className={field} />
        </label>
      )}
      <label className="block text-[12px] text-slate-600">
        Message
        <textarea rows={8} maxLength={20000} value={String(payload.body ?? "")} onChange={(e) => onChange({ ...payload, body: e.target.value })} className={field} />
      </label>
    </div>
  );
}

/** An action waiting for the user's OK, answerable right in the conversation. Emails and Teams
 *  messages show what will be sent; with `editable` the person can change it before sending. */
export function ApprovalNotice({ a, decided, onDecide, editable = false }: {
  a: Pick<ApprovalCard, "id" | "summary" | "warnings"> & { tool?: string; payload?: Record<string, unknown> };
  decided?: Decision;
  onDecide: (id: string, approve: boolean, payload?: Record<string, unknown>) => Promise<void>;
  editable?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState<Record<string, unknown> | null>(null);
  const tool = a.tool ?? "";
  const canEdit = editable && !!a.payload && (MAIL_TOOLS.has(tool) || tool === "post_teams_message");
  const decide = async (approve: boolean) => {
    setBusy(true);
    try {
      await onDecide(a.id, approve, approve && draft ? draft : undefined);
    } finally {
      setBusy(false);
    }
  };
  const label = tool === "send_email" || tool === "post_teams_message" ? "Send" : tool === "draft_email" ? "Save draft" : "Approve";
  return (
    <div className="mt-1.5 mb-2 rounded-md border border-amber-200 bg-amber-50/70 p-3 text-sm text-amber-950">
      <div className="flex items-start gap-2.5">
        <IconShield className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
        <div className="min-w-0 flex-1">
          {!decided && <div className="text-[11.5px] font-semibold tracking-wide text-amber-800 uppercase">Waiting for your approval</div>}
          <div className="font-medium">{a.summary}</div>
          {a.warnings.length > 0 && (
            <ul className="mt-1 space-y-0.5">
              {a.warnings.map((w) => (
                <li key={w} className="flex gap-2 text-[13px] text-amber-900">
                  <span className="mt-[7px] h-1 w-1 shrink-0 rounded-full bg-amber-600" aria-hidden="true" />
                  <span>{w}</span>
                </li>
              ))}
            </ul>
          )}
          {a.payload && !draft && <ActionPreview tool={tool} payload={a.payload} />}
          {draft && !decided && <ActionEditor tool={tool} payload={draft} onChange={setDraft} />}
        </div>
      </div>
      {decided ? (
        <div className={`mt-2 flex items-center gap-1.5 pl-[26px] text-[13px] font-medium ${decided === "approved" ? "text-emerald-700" : decided === "rejected" ? "text-slate-500" : "text-rose-700"}`}>
          {decided === "approved" && <IconCheck className="h-3.5 w-3.5" />}
          {decided === "approved"
            ? tool === "send_email" || tool === "post_teams_message"
              ? "Sent"
              : "Approved"
            : decided === "rejected"
              ? "Declined"
              : "Couldn't do that. Check the details, or try in Approvals."}
        </div>
      ) : (
        <div className="mt-2.5 flex flex-wrap items-center gap-2 pl-[26px]">
          <button
            disabled={busy}
            onClick={() => decide(true)}
            className="rounded-lg bg-slate-900 px-3 py-1.5 text-[13px] font-medium text-white transition hover:bg-slate-700 disabled:opacity-50"
          >
            {draft ? `${label} edited` : label}
          </button>
          {canEdit && (
            <button
              disabled={busy}
              onClick={() => setDraft(draft ? null : { ...a.payload })}
              className="rounded-lg border border-amber-300 bg-white px-3 py-1.5 text-[13px] text-slate-700 transition hover:bg-amber-100/60 disabled:opacity-50"
            >
              {draft ? "Discard edits" : "Edit"}
            </button>
          )}
          <button
            disabled={busy}
            onClick={() => decide(false)}
            className="rounded-lg border border-amber-300 bg-white px-3 py-1.5 text-[13px] text-slate-700 transition hover:bg-amber-100/60 disabled:opacity-50"
          >
            Decline
          </button>
        </div>
      )}
    </div>
  );
}
