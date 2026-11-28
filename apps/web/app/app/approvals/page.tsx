"use client";

import { useCallback, useEffect, useState } from "react";
import { Card, useMe } from "@/components/Authed";
import { Badge, ErrorBox, btn, btnPrimary, input } from "@cos/ui";
import { api, ApiError, errorText, type Approval } from "@cos/api-client";
import { useLiveRefresh } from "@/components/LiveEvents";

const TOOL_LABELS: Record<string, string> = {
  send_email: "Send email",
  draft_email: "Draft email",
  schedule_meeting: "Schedule meeting",
  respond_to_invite: "Respond to invitation",
  post_teams_message: "Teams message",
  task_plan: "Task plan",
};

type PlanPayload = { title?: string; plan?: { summary?: string; steps?: { description?: string; tool_hint?: string | null }[] } };

/** A task plan is approved or rejected as a whole; it is shown read-only. */
function TaskPlanView({ payload }: { payload: Record<string, unknown> }) {
  const p = payload as PlanPayload;
  const steps = p.plan?.steps ?? [];
  return (
    <div className="rounded-md border border-slate-200 p-3 text-sm dark:border-slate-800">
      {p.title && <div className="font-medium">{p.title}</div>}
      {p.plan?.summary && <p className="mt-1 text-slate-600 dark:text-slate-300">{p.plan.summary}</p>}
      {steps.length > 0 ? (
        <ol className="mt-3 list-decimal space-y-1 pl-5">
          {steps.map((s, i) => (
            <li key={i}>
              {s.description}
              {s.tool_hint && <span className="ml-1 text-xs text-slate-400">({s.tool_hint})</span>}
            </li>
          ))}
        </ol>
      ) : (
        <p className="mt-2 text-slate-500">No steps listed.</p>
      )}
      <p className="mt-3 text-xs text-slate-500">
        Approving starts the task. Actions in the always-ask list will still come back to you one by one.
      </p>
    </div>
  );
}

const LIST_FIELDS = new Set(["to", "cc", "attendees"]);
type Draft = Record<string, string | boolean>;

function toDraft(payload: Record<string, unknown>): Draft {
  const d: Draft = {};
  for (const [k, v] of Object.entries(payload)) {
    if (Array.isArray(v)) d[k] = v.join(", ");
    else if (typeof v === "boolean") d[k] = v;
    else d[k] = v == null ? "" : String(v);
  }
  return d;
}

function fromDraft(d: Draft, original: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(d)) {
    if (LIST_FIELDS.has(k)) out[k] = String(v).split(/[,;\s]+/).map((x) => x.trim()).filter(Boolean);
    else if (typeof v === "boolean") out[k] = v;
    else if (v === "" && original[k] == null) out[k] = null;
    else out[k] = v;
  }
  return out;
}

function recipients(tool: string, d: Draft): string[] {
  const fields = tool === "schedule_meeting" ? ["attendees"] : tool.endsWith("_email") ? ["to", "cc"] : [];
  return fields.flatMap((f) => String(d[f] ?? "").split(/[,;\s]+/).map((x) => x.trim()).filter(Boolean));
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block text-xs font-medium text-slate-600 dark:text-slate-300">
      {label}
      <div className="mt-1">{children}</div>
    </label>
  );
}

function PayloadForm({ tool, draft, set }: { tool: string; draft: Draft; set: (k: string, v: string | boolean) => void }) {
  const text = (k: string, label: string, opts: { area?: boolean; placeholder?: string } = {}) => (
    <Field label={label}>
      {opts.area ? (
        <textarea rows={6} value={String(draft[k] ?? "")} onChange={(e) => set(k, e.target.value)} className={input} />
      ) : (
        <input value={String(draft[k] ?? "")} placeholder={opts.placeholder} onChange={(e) => set(k, e.target.value)} className={input} />
      )}
    </Field>
  );
  if (tool === "send_email" || tool === "draft_email") {
    return (
      <div className="grid grid-cols-1 gap-3">
        {text("to", "To", { placeholder: "comma-separated" })}
        {text("cc", "Cc", { placeholder: "comma-separated" })}
        {!draft.reply_to_id && text("subject", "Subject")}
        {draft.reply_to_id ? <p className="text-xs text-slate-500">Reply in the existing thread (subject kept).</p> : null}
        {text("body", "Message", { area: true })}
      </div>
    );
  }
  if (tool === "schedule_meeting") {
    return (
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div className="sm:col-span-2">{text("subject", "Subject")}</div>
        <div className="sm:col-span-2">{text("attendees", "Attendees", { placeholder: "comma-separated" })}</div>
        <Field label="Start (your time)">
          <input type="datetime-local" value={String(draft.start ?? "")} onChange={(e) => set("start", e.target.value)} className={input} />
        </Field>
        <Field label="End (your time)">
          <input type="datetime-local" value={String(draft.end ?? "")} onChange={(e) => set("end", e.target.value)} className={input} />
        </Field>
        <label className="flex items-center gap-2 text-sm sm:col-span-2">
          <input type="checkbox" checked={Boolean(draft.online)} onChange={(e) => set("online", e.target.checked)} />
          Teams meeting
        </label>
        <div className="sm:col-span-2">{text("body", "Agenda", { area: true })}</div>
      </div>
    );
  }
  if (tool === "respond_to_invite") {
    return (
      <div className="grid grid-cols-1 gap-3">
        <Field label="Response">
          <select value={String(draft.response ?? "accept")} onChange={(e) => set("response", e.target.value)} className={input}>
            <option value="accept">Accept</option>
            <option value="tentative">Tentative</option>
            <option value="decline">Decline</option>
          </select>
        </Field>
        {text("comment", "Comment")}
      </div>
    );
  }
  if (tool === "post_teams_message") return <div className="grid grid-cols-1 gap-3">{text("text", "Message", { area: true })}</div>;
  return <pre className="text-xs whitespace-pre-wrap">{JSON.stringify(draft, null, 2)}</pre>;
}

function PendingCard({ a, onDone }: { a: Approval; onDone: (msg: string) => void }) {
  const me = useMe();
  const [draft, setDraft] = useState<Draft>(() => toDraft(a.payload));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const isPlan = a.tool === "task_plan";
  const original = toDraft(a.payload);
  const edited = !isPlan && JSON.stringify(draft) !== JSON.stringify(original);
  const domain = me.email.split("@")[1]?.toLowerCase();
  const rcpts = recipients(a.tool, draft);
  const allInternal = !isPlan && rcpts.length > 0 && !!domain && rcpts.every((r) => r.toLowerCase().endsWith(`@${domain}`));
  const expires = new Date(a.expires_at);

  const run = async (fn: () => Promise<Approval>) => {
    setBusy(true);
    setError(null);
    try {
      const r = await fn();
      onDone(
        r.status === "executed"
          ? `Done: ${a.summary}`
          : r.status === "rejected"
            ? `Rejected: ${a.summary}`
            : `${a.summary}: ${r.status}${r.error ? ` (${r.error})` : ""}`,
      );
    } catch (err) {
      const msg =
        err instanceof ApiError && err.status === 409
          ? "This was already decided elsewhere."
          : err instanceof ApiError && err.status === 410
            ? "This approval has expired. Ask the assistant again if it's still needed."
            : err instanceof ApiError && err.status === 422
              ? `Not allowed: ${errorText(err)}`
              : errorText(err, "Couldn't complete the action.");
      setError(msg);
      if (err instanceof ApiError && (err.status === 409 || err.status === 410)) setTimeout(() => onDone(""), 1500);
    } finally {
      setBusy(false);
    }
  };

  return (
    <li className="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <Badge tone="info">{TOOL_LABELS[a.tool] ?? a.tool}</Badge>
          <h2 className="mt-1 font-semibold break-words">{a.summary}</h2>
          {a.rationale && <p className="text-sm text-slate-500">Why: {a.rationale}</p>}
        </div>
        <span className="text-xs text-slate-500">Expires {expires.toLocaleString()}</span>
      </div>
      {a.warnings.length > 0 && (
        <ul className="mt-3 space-y-1 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
          {a.warnings.map((w) => (
            <li key={w}>⚠ {w}</li>
          ))}
        </ul>
      )}
      <div className="mt-4">
        {isPlan ? (
          <TaskPlanView payload={a.payload} />
        ) : (
          <PayloadForm tool={a.tool} draft={draft} set={(k, v) => setDraft((d) => ({ ...d, [k]: v }))} />
        )}
      </div>
      {error && (
        <div className="mt-3">
          <ErrorBox>{error}</ErrorBox>
        </div>
      )}
      <div className="mt-4 flex flex-wrap items-center gap-2">
        <button className={btnPrimary} disabled={busy} onClick={() => run(() => api.approve(a.id, edited ? fromDraft(draft, a.payload) : undefined))}>
          {busy ? "Working…" : isPlan ? "Approve plan" : edited ? "Approve with edits" : "Approve"}
        </button>
        {allInternal && (
          <button
            className={btn}
            disabled={busy}
            title="Future actions of this kind to internal recipients only will run without asking"
            onClick={() => run(() => api.approve(a.id, edited ? fromDraft(draft, a.payload) : undefined, true))}
          >
            Approve & always allow for internal
          </button>
        )}
        {edited && (
          <button className={btn} disabled={busy} onClick={() => setDraft(original)}>
            Undo edits
          </button>
        )}
        {!rejecting ? (
          <button className={`${btn} text-rose-700`} disabled={busy} onClick={() => setRejecting(true)}>
            Reject
          </button>
        ) : (
          <span className="flex min-w-0 flex-1 flex-wrap gap-2">
            <input
              aria-label="Reason (optional)"
              placeholder="Reason (optional)"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              className={`${input} min-w-0 flex-1`}
              maxLength={1000}
            />
            <button className={`${btn} text-rose-700`} disabled={busy} onClick={() => run(() => api.reject(a.id, reason))}>
              Confirm reject
            </button>
          </span>
        )}
      </div>
    </li>
  );
}

const STATUS_TONE: Record<string, "good" | "bad" | "warn" | "neutral"> = {
  executed: "good",
  failed: "bad",
  rejected: "neutral",
  expired: "warn",
  executing: "warn",
};

function History({ items }: { items: Approval[] }) {
  if (items.length === 0) return <p className="text-sm text-slate-500">No decisions yet.</p>;
  return (
    <ul className="divide-y divide-slate-200 rounded-xl border border-slate-200 bg-white dark:divide-slate-800 dark:border-slate-800 dark:bg-slate-900">
      {items.map((a) => (
        <li key={a.id} className="px-4 py-3 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={STATUS_TONE[a.status] ?? "neutral"}>{a.status}</Badge>
            <span className="min-w-0 flex-1 truncate font-medium">{a.summary}</span>
            {a.edited && <Badge>edited</Badge>}
            <span className="text-xs text-slate-500">{new Date(a.decided_at ?? a.created_at).toLocaleString()}</span>
          </div>
          {a.error && <div className="mt-1 text-xs text-rose-700">{a.error}</div>}
          {a.reject_reason && <div className="mt-1 text-xs text-slate-500">Reason: {a.reject_reason}</div>}
          {a.result && typeof a.result.web_link === "string" && (
            <a href={a.result.web_link} target="_blank" rel="noreferrer" className="mt-1 block text-xs text-brand-700 hover:underline">
              Open in Outlook
            </a>
          )}
        </li>
      ))}
    </ul>
  );
}

function Rules() {
  const [rules, setRules] = useState<{ tool: string; scope: string }[] | null>(null);
  useEffect(() => {
    api.policy().then((r) => setRules(r.auto_allow)).catch(() => setRules([]));
  }, []);
  return (
    <Card title="Auto-approval rules">
      <p className="mb-3 text-sm text-slate-500">
        External recipients and flagged threads always need your approval, whatever the rules say.
      </p>
      {rules === null ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : rules.length === 0 ? (
        <p className="text-sm text-slate-500">No rules. Every action waits for you.</p>
      ) : (
        <ul className="divide-y divide-slate-200 dark:divide-slate-800">
          {rules.map((r, i) => (
            <li key={`${r.tool}-${i}`} className="flex items-center justify-between gap-2 py-2 text-sm">
              <span>
                {TOOL_LABELS[r.tool] ?? r.tool} — {r.scope === "internal_only" ? "internal recipients only" : r.scope}
              </span>
              <button className={btn} onClick={async () => setRules((await api.deletePolicyRule(i)).auto_allow)}>
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function Approvals() {
  const [view, setView] = useState<"pending" | "history">("pending");
  const [items, setItems] = useState<Approval[] | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .approvals(view)
      .then((r) => setItems(r.approvals))
      .catch((err) => setError(errorText(err)));
  }, [view]);
  useEffect(load, [load]);
  useLiveRefresh(load, (e) => e.type === "approval.created");

  return (
    <>
      <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Approvals</h1>
        <div className="flex rounded-lg border border-slate-300 p-0.5 text-sm dark:border-slate-700" role="tablist">
          {(["pending", "history"] as const).map((v) => (
            <button
              key={v}
              role="tab"
              aria-selected={view === v}
              onClick={() => {
                setItems(null);
                setMessage(null);
                setError(null);
                setView(v);
              }}
              className={`rounded-md px-3 py-1 capitalize ${view === v ? "bg-brand-600 text-white" : "hover:bg-slate-100 dark:hover:bg-slate-900"}`}
            >
              {v}
            </button>
          ))}
        </div>
      </div>
      {message && <p className="mb-4 rounded-md bg-emerald-50 p-3 text-sm text-emerald-800">{message}</p>}
      {error && <ErrorBox>{error}</ErrorBox>}
      {items === null ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : view === "pending" ? (
        items.length === 0 ? (
          <p className="text-sm text-slate-500">Nothing waiting for your approval.</p>
        ) : (
          <ul className="space-y-4">
            {items.map((a) => (
              <PendingCard
                key={a.id}
                a={a}
                onDone={(msg) => {
                  if (msg) setMessage(msg);
                  load();
                }}
              />
            ))}
          </ul>
        )
      ) : (
        <History items={items} />
      )}
      <div className="mt-8">
        <Rules />
      </div>
    </>
  );
}

export default function ApprovalsPage() {
  return (
    <>
      <Approvals />
    </>
  );
}
