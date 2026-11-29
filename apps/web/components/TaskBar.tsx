"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ACTIVE_TASK_STATES, api, errorText, type Approval, type Task } from "@cos/api-client";
import { ApprovalNotice, type Decision } from "@/components/chat";
import { useLiveEvents } from "@/components/LiveEvents";
import { ACTION_LABELS, StateBadge, TaskStatusIcon, availableActions } from "@/components/tasks";
import { useWorkspace } from "@/components/Workspace";
import { IconShield, IconX } from "@/components/icons";

const DAY_MS = 86_400_000;
const MAX_FINISHED = 5;
const REFRESH_MS = 60_000;

type Open = { kind: "task"; id: string } | { kind: "approval"; approval: Approval };

function upsert(list: Task[], t: Task): Task[] {
  return list.some((x) => x.id === t.id) ? list.map((x) => (x.id === t.id ? t : x)) : [t, ...list];
}

const chip =
  "flex h-8 max-w-[230px] shrink-0 items-center gap-2 rounded-full border px-3 text-[12.5px] transition focus-visible:outline-offset-1";

function TaskDetails({ task, onChange, onClose }: { task: Task; onChange: (t: Task) => void; onClose: () => void }) {
  const ws = useWorkspace();
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const pct = Math.min(100, Math.round((task.usage.steps / Math.max(1, task.budget.max_steps)) * 100));

  const act = async (action: keyof typeof ACTION_LABELS) => {
    if (action === "cancel" && !window.confirm("Cancel this task? It cannot be resumed.")) return;
    setBusy(action);
    setError(null);
    try {
      onChange(await api.taskAction(task.id, action));
    } catch (err) {
      setError(errorText(err, `Could not ${action} the task.`));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-3">
      <div className="flex items-start gap-2.5">
        <span className="mt-0.5">
          <TaskStatusIcon state={task.state} className="h-4 w-4" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-[14px] leading-snug font-medium text-slate-900">{task.title || "Task"}</div>
          {task.goal && task.goal !== task.title && <p className="mt-1 line-clamp-3 text-[13px] text-slate-600">{task.goal}</p>}
        </div>
        <StateBadge state={task.state} />
      </div>
      <div>
        <div className="flex justify-between text-[12px] text-slate-500">
          <span>
            {task.usage.steps} of {task.budget.max_steps} steps
          </span>
          {task.usage.tokens > 0 && <span>{task.usage.tokens.toLocaleString()} tokens</span>}
        </div>
        <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-100" role="progressbar" aria-valuenow={task.usage.steps} aria-valuemin={0} aria-valuemax={task.budget.max_steps} aria-label="Steps used">
          <div className={`h-full rounded-full ${task.state === "completed" ? "bg-emerald-500" : ["failed", "rejected"].includes(task.state) ? "bg-rose-400" : "bg-brand-500"}`} style={{ width: `${pct}%` }} />
        </div>
      </div>
      {task.state === "completed" && task.result?.summary && <p className="rounded-lg bg-emerald-50/70 p-2.5 text-[13px] text-emerald-900">{task.result.summary}</p>}
      {task.error && <p className="rounded-lg bg-rose-50 p-2.5 text-[13px] text-rose-800">{task.error}</p>}
      {task.state === "paused" && task.paused_reason && <p className="rounded-lg bg-amber-50 p-2.5 text-[13px] text-amber-900">Paused: {task.paused_reason}</p>}
      {error && <p className="text-[13px] text-rose-700">{error}</p>}
      <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
        {availableActions(task.state).map((a) => (
          <button
            key={a}
            onClick={() => act(a)}
            disabled={busy !== null}
            className={`rounded-lg border px-2.5 py-1.5 text-[13px] transition disabled:opacity-50 ${a === "cancel" ? "border-rose-200 text-rose-700 hover:bg-rose-50" : "border-line text-slate-700 hover:bg-slate-50"}`}
          >
            {busy === a ? "…" : ACTION_LABELS[a]}
          </button>
        ))}
        <span className="flex-1" />
        {task.conversation_id && (
          <button
            onClick={() => {
              onClose();
              ws.selectConversation(task.conversation_id ?? null);
            }}
            className="rounded-lg px-2 py-1.5 text-[13px] text-brand-700 hover:bg-brand-50"
          >
            Open chat
          </button>
        )}
        <Link href={`/app/tasks/${task.id}`} onClick={onClose} className="rounded-lg px-2 py-1.5 text-[13px] text-brand-700 hover:bg-brand-50">
          Open details
        </Link>
      </div>
    </div>
  );
}

/**
 * A slim strip of what the agent is doing: active tasks, tasks finished in the last day and
 * approvals waiting outside the open chat. Hidden when there is nothing to show.
 */
export function TaskBar() {
  const ws = useWorkspace();
  const pathname = usePathname();
  const [active, setActive] = useState<Task[]>([]);
  const [finished, setFinished] = useState<Task[]>([]);
  const [open, setOpen] = useState<Open | null>(null);
  const [anchor, setAnchor] = useState<DOMRect | null>(null);
  const [decisions, setDecisions] = useState<Record<string, Decision>>({});
  const [now, setNow] = useState(() => Date.now());
  const pop = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const strip = useRef<HTMLDivElement>(null);

  const load = useCallback(() => {
    api.tasks("active").then((r) => setActive(r.tasks)).catch(() => undefined);
    api
      .tasks("finished")
      .then((r) => {
        setFinished(r.tasks);
        setNow(Date.now());
      })
      .catch(() => undefined);
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(load, REFRESH_MS);
    return () => clearInterval(t);
  }, [load]);

  const apply = useCallback((t: Task) => {
    const live = ACTIVE_TASK_STATES.includes(t.state);
    setActive((all) => (live ? upsert(all, t) : all.filter((x) => x.id !== t.id)));
    setFinished((all) => (live ? all.filter((x) => x.id !== t.id) : upsert(all, t)));
  }, []);

  useLiveEvents((e) => {
    if (e.type === "task.updated") apply(e.data);
    if (e.type === "approval.created") ws.reloadApprovals();
  });

  const recent = useMemo(
    () =>
      finished
        .filter((t) => now - Date.parse(t.finished_at ?? t.updated_at) < DAY_MS)
        .sort((a, b) => Date.parse(b.finished_at ?? b.updated_at) - Date.parse(a.finished_at ?? a.updated_at))
        .slice(0, MAX_FINISHED),
    [finished, now],
  );
  const openChat = pathname === "/app" ? ws.selection.id : null;
  const needsYou = ws.approvals.filter((a) => !(openChat && a.conversation_id === openChat));
  const tasks = [...active, ...recent];

  const close = useCallback((refocus: boolean) => {
    setOpen(null);
    setAnchor(null);
    if (refocus) trigger.current?.focus();
  }, []);

  const toggle = (next: Open, el: HTMLButtonElement) => {
    const same =
      open && ((open.kind === "task" && next.kind === "task" && open.id === next.id) || (open.kind === "approval" && next.kind === "approval" && open.approval.id === next.approval.id));
    if (same) return close(false);
    trigger.current = el;
    setOpen(next);
    setAnchor(el.getBoundingClientRect());
  };

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (pop.current?.contains(t) || trigger.current?.contains(t)) return;
      close(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && close(true);
    // Follow the chip when the strip scrolls (focusing a half-hidden chip scrolls it) or the window resizes.
    const onMove = () => trigger.current?.isConnected && setAnchor(trigger.current.getBoundingClientRect());
    const s = strip.current;
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", onMove);
    s?.addEventListener("scroll", onMove);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", onMove);
      s?.removeEventListener("scroll", onMove);
    };
  }, [open, close]);

  const decide = useCallback(
    async (id: string, approve: boolean) => {
      try {
        if (approve) await api.approve(id);
        else await api.reject(id);
        setDecisions((d) => ({ ...d, [id]: approve ? "approved" : "rejected" }));
      } catch {
        setDecisions((d) => ({ ...d, [id]: "error" }));
      }
      ws.reloadApprovals();
    },
    [ws],
  );

  // Keep the bar while a popover is open, so a just-answered approval can show its outcome.
  if (!tasks.length && !needsYou.length && !open) return null;

  // Place the popover under its chip, kept inside the window.
  const pos = anchor
    ? (() => {
        const width = Math.min(380, window.innerWidth - 24);
        return { top: anchor.bottom + 6, left: Math.min(Math.max(12, anchor.left), window.innerWidth - width - 12), width };
      })()
    : null;

  const openTask = open?.kind === "task" ? (tasks.find((t) => t.id === open.id) ?? finished.find((t) => t.id === open.id) ?? null) : null;

  return (
    <div className="shrink-0 border-b border-line">
      <div ref={strip} className="flex items-center gap-2 overflow-x-auto px-3 py-2 [scrollbar-width:none] hover:[scrollbar-width:thin] sm:px-4" role="toolbar" aria-label="Tasks and approvals">
        {needsYou.map((a) => {
          const isOpen = open?.kind === "approval" && open.approval.id === a.id;
          return (
            <button
              key={a.id}
              onClick={(e) => toggle({ kind: "approval", approval: a }, e.currentTarget)}
              aria-expanded={isOpen}
              aria-haspopup="dialog"
              title={a.summary}
              className={`${chip} border-amber-200 bg-amber-50 text-amber-900 hover:border-amber-300 hover:bg-amber-100/70 ${isOpen ? "ring-3 ring-amber-200/60" : ""}`}
            >
              <IconShield className="h-3.5 w-3.5 shrink-0 text-amber-600" />
              <span className="shrink-0 font-medium">Needs you</span>
              <span className="truncate text-amber-800">{a.summary}</span>
            </button>
          );
        })}
        {tasks.map((t) => {
          const isOpen = open?.kind === "task" && open.id === t.id;
          return (
            <button
              key={t.id}
              onClick={(e) => toggle({ kind: "task", id: t.id }, e.currentTarget)}
              aria-expanded={isOpen}
              aria-haspopup="dialog"
              title={t.title}
              className={`${chip} border-line bg-white text-slate-700 hover:border-line-strong ${isOpen ? "border-line-strong ring-3 ring-black/[0.04]" : ""}`}
            >
              <TaskStatusIcon state={t.state} />
              <span className="truncate">{t.title || "Task"}</span>
              <span className="shrink-0 text-slate-400">
                {t.usage.steps} step{t.usage.steps === 1 ? "" : "s"}
              </span>
            </button>
          );
        })}
      </div>

      {open && pos && (
        <div
          ref={pop}
          role="dialog"
          aria-label={open.kind === "task" ? "Task details" : "Approval"}
          className="fixed z-50 animate-fade-in rounded-xl border border-line bg-white p-3.5 shadow-[0_16px_40px_-12px_rgb(0_0_0/0.22),0_2px_6px_rgb(0_0_0/0.05)]"
          style={{ top: pos.top, left: pos.left, width: pos.width }}
        >
          <button
            onClick={() => close(true)}
            aria-label="Close"
            className="absolute top-2 right-2 flex h-7 w-7 items-center justify-center rounded-md text-slate-400 hover:bg-black/[0.05] hover:text-slate-700"
          >
            <IconX className="h-3.5 w-3.5" />
          </button>
          {open.kind === "task" ? (
            openTask ? (
              <div className="pr-6">
                <TaskDetails task={openTask} onChange={apply} onClose={() => close(false)} />
              </div>
            ) : (
              <p className="text-[13px] text-slate-500">This task is no longer listed.</p>
            )
          ) : (
            <div className="pr-6">
              <ApprovalNotice a={open.approval} decided={decisions[open.approval.id]} onDecide={decide} />
              <div className="flex gap-1">
                {open.approval.conversation_id && (
                  <button
                    onClick={() => {
                      close(false);
                      ws.selectConversation(open.approval.conversation_id ?? null);
                    }}
                    className="rounded-lg px-2 py-1.5 text-[13px] text-brand-700 hover:bg-brand-50"
                  >
                    Open chat
                  </button>
                )}
                {open.approval.task_id && (
                  <Link href={`/app/tasks/${open.approval.task_id}`} onClick={() => close(false)} className="rounded-lg px-2 py-1.5 text-[13px] text-brand-700 hover:bg-brand-50">
                    Open task
                  </Link>
                )}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
