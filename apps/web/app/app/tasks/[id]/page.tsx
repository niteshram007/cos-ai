"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, errorText, type TaskDetail } from "@cos/api-client";
import { Card, ErrorBox, btn, fmtTime } from "@cos/ui";
import { useLiveEvents } from "@/components/LiveEvents";
import { ACTION_LABELS, STEP_TONE, StateBadge, availableActions } from "@/components/tasks";
import { ApprovalNotice, type Decision } from "@/components/chat";
import { useWorkspace } from "@/components/Workspace";

function duration(start: string | null, end: string | null): string {
  if (!start) return "";
  const s = Math.max(0, Math.round(((end ? Date.parse(end) : Date.parse(start)) - Date.parse(start)) / 1000));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}

export default function TaskDetailPage() {
  const { id } = useParams<{ id: string }>();
  const [task, setTask] = useState<TaskDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const ws = useWorkspace();
  const [decisions, setDecisions] = useState<Record<string, Decision>>({});
  const decide = async (approvalId: string, approve: boolean) => {
    try {
      if (approve) await api.approve(approvalId);
      else await api.reject(approvalId);
      setDecisions((d) => ({ ...d, [approvalId]: approve ? "approved" : "rejected" }));
    } catch {
      setDecisions((d) => ({ ...d, [approvalId]: "error" }));
    }
    ws.reloadApprovals();
  };
  const reloadTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const load = useCallback(() => {
    api
      .task(id)
      .then((t) => {
        setTask(t);
        setError(null);
      })
      .catch((err) =>
        setError(err instanceof ApiError && err.status === 404 ? "Task not found." : errorText(err, "Could not load the task.")),
      );
  }, [id]);

  useEffect(() => {
    load();
    return () => {
      if (reloadTimer.current) clearTimeout(reloadTimer.current);
    };
  }, [load]);

  const scheduleReload = useCallback(() => {
    if (reloadTimer.current) clearTimeout(reloadTimer.current);
    reloadTimer.current = setTimeout(load, 400);
  }, [load]);

  const { connected } = useLiveEvents((e) => {
    if (e.type === "task.updated" && e.data.id === id) {
      setTask((cur) => (cur ? { ...cur, ...e.data } : cur));
    } else if (e.type === "task.event" && e.data.task_id === id) {
      setTask((cur) =>
        cur && !cur.events.some((x) => x.id === e.data.event.id) ? { ...cur, events: [...cur.events, e.data.event] } : cur,
      );
      scheduleReload(); // steps are not pushed individually; refresh them
    }
  });

  useEffect(() => {
    if (connected) return;
    const t = setInterval(load, 15_000);
    return () => clearInterval(t);
  }, [connected, load]);

  const act = async (action: keyof typeof ACTION_LABELS) => {
    if (action === "cancel" && !window.confirm("Cancel this task? It cannot be resumed.")) return;
    setBusy(action);
    setError(null);
    try {
      const updated = await api.taskAction(id, action);
      setTask((cur) => (cur ? { ...cur, ...updated } : cur));
      scheduleReload();
    } catch (err) {
      setError(errorText(err, `Could not ${action} the task.`));
    } finally {
      setBusy(null);
    }
  };

  if (!task) {
    return (
      <div className="space-y-3">
        <Link href="/app/chat" className="text-xs text-brand-700 hover:underline">
          Back to chat
        </Link>
        {error ? <ErrorBox>{error}</ErrorBox> : <p className="text-sm text-slate-500">Loading…</p>}
      </div>
    );
  }

  const waiting = task.steps.filter((s) => s.state === "awaiting_approval");
  return (
    <div className="space-y-6">
      <div>
        <Link href="/app/chat" className="text-xs text-brand-700 hover:underline">
          Back to chat
        </Link>
        <div className="mt-2 flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h1 className="text-2xl font-semibold break-words">{task.title || "Task"}</h1>
            <p className="mt-1 text-sm break-words whitespace-pre-wrap text-slate-600 dark:text-slate-300">{task.goal}</p>
          </div>
          <StateBadge state={task.state} />
        </div>
        <div className="mt-3 flex flex-wrap gap-2">
          {task.conversation_id && (
            <button onClick={() => ws.selectConversation(task.conversation_id ?? null)} className={btn}>
              Open chat
            </button>
          )}
          {availableActions(task.state).map((a) => (
            <button
              key={a}
              onClick={() => act(a)}
              disabled={busy !== null}
              className={a === "cancel" ? `${btn} text-rose-700 dark:text-rose-400` : btn}
            >
              {busy === a ? "…" : ACTION_LABELS[a]}
            </button>
          ))}
        </div>
      </div>

      {error && <ErrorBox>{error}</ErrorBox>}
      {task.paused_reason && task.state === "paused" && (
        <p className="rounded-md bg-amber-50 p-3 text-sm text-amber-900">Paused: {task.paused_reason}</p>
      )}
      {task.error && <ErrorBox>{task.error}</ErrorBox>}
      {waiting.length > 0 && (
        <div className="space-y-2">
          {ws.approvals
            .filter((a) => a.task_id === task.id || waiting.some((st) => st.approval_id === a.id))
            .map((a) => (
              <ApprovalNotice key={a.id} a={a} decided={decisions[a.id]} onDecide={decide} />
            ))}
          {!ws.approvals.some((a) => a.task_id === task.id || waiting.some((st) => st.approval_id === a.id)) && (
            <p className="rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">Waiting for your approval.</p>
          )}
        </div>
      )}
      {task.result && (
        <Card title="Result">
          <p className="text-sm whitespace-pre-wrap">{task.result.summary}</p>
        </Card>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <Card title="Plan">
          {task.plan ? (
            <>
              <p className="text-sm text-slate-600 dark:text-slate-300">{task.plan.summary}</p>
              <ol className="mt-3 list-decimal space-y-1 pl-5 text-sm">
                {task.plan.steps.map((s, i) => (
                  <li key={i}>
                    {s.description}
                    {s.tool_hint && <span className="ml-1 text-xs text-slate-400">({s.tool_hint})</span>}
                  </li>
                ))}
              </ol>
            </>
          ) : (
            <p className="text-sm text-slate-500">{task.state === "planning" || task.state === "created" ? "Planning…" : "No plan."}</p>
          )}
          <p className="mt-4 text-xs text-slate-400">
            {task.usage.steps}/{task.budget.max_steps} steps · {task.usage.tokens.toLocaleString()} tokens
            {task.budget.max_cost_usd
              ? ` · $${(task.usage.cost_usd ?? 0).toFixed(2)} of $${task.budget.max_cost_usd.toFixed(2)} spent`
              : ""}{" "}
            · budget {Math.round(task.budget.max_seconds / 60)} min
          </p>
        </Card>

        <Card title="Steps">
          {task.steps.length === 0 ? (
            <p className="text-sm text-slate-500">No steps yet.</p>
          ) : (
            <ol className="space-y-3">
              {task.steps
                .slice()
                .sort((a, b) => a.index - b.index)
                .map((s) => (
                  <li key={s.id} className="flex gap-3">
                    <span className={`mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full ${STEP_TONE[s.state] ?? "bg-slate-300"}`} aria-label={s.state} />
                    <div className="min-w-0 flex-1">
                      <div className="text-sm">
                        <span className="font-medium">{s.tool ?? s.kind}</span>
                        {s.summary && <span className="text-slate-600 dark:text-slate-300"> — {s.summary}</span>}
                      </div>
                      <div className="text-xs text-slate-400">
                        {s.state.replace("_", " ")}
                        {s.started_at ? ` · ${fmtTime(s.started_at)} · ${duration(s.started_at, s.finished_at)}` : ""}
                      </div>
                      {s.error && <div className="mt-1 text-xs break-words text-rose-700">{s.error}</div>}
                    </div>
                  </li>
                ))}
            </ol>
          )}
        </Card>
      </div>

      <Card title="Activity">
        {task.events.length === 0 ? (
          <p className="text-sm text-slate-500">No events yet.</p>
        ) : (
          <ul className="max-h-96 space-y-1 overflow-y-auto font-mono text-xs">
            {task.events
              .slice()
              .reverse()
              .map((e) => (
                <li key={e.id} className="flex gap-3 break-words">
                  <span className="shrink-0 text-slate-400">{fmtTime(e.created_at)}</span>
                  <span className="shrink-0 font-semibold">{e.type}</span>
                  <span className="min-w-0 truncate text-slate-500" title={JSON.stringify(e.data)}>
                    {JSON.stringify(e.data)}
                  </span>
                </li>
              ))}
          </ul>
        )}
        <p className="mt-3 text-xs text-slate-400">{connected ? "Live" : "Reconnecting — refreshing every 15 seconds"}</p>
      </Card>
    </div>
  );
}
