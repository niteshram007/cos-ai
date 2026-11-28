"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, errorText, type Device, type Task } from "@cos/api-client";
import { Card, ErrorBox, btn, btnPrimary, fmtWhen, input } from "@cos/ui";
import { useLiveEvents } from "@/components/LiveEvents";
import { StateBadge } from "@/components/tasks";

type Tab = "active" | "finished";

function NewTask({ devices, onCreated }: { devices: Device[]; onCreated: (t: Task) => void }) {
  const [goal, setGoal] = useState("");
  const [deviceId, setDeviceId] = useState("");
  const [askPlan, setAskPlan] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!goal.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const task = await api.createTask({
        goal: goal.trim(),
        device_id: deviceId || null,
        autonomy: askPlan ? "ask_plan" : "auto",
      });
      setGoal("");
      onCreated(task);
    } catch (err) {
      setError(errorText(err, "Could not create the task."));
    } finally {
      setBusy(false);
    }
  };

  const active = devices.filter((d) => d.status === "active");
  return (
    <Card title="New task">
      <form onSubmit={submit} className="space-y-3">
        <textarea
          value={goal}
          onChange={(e) => setGoal(e.target.value)}
          rows={3}
          maxLength={4000}
          placeholder="What should your Chief of Staff do? e.g. “Summarise the PDFs in ~/Board and draft a one-page brief.”"
          className={input}
        />
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
          <label className="flex min-w-0 items-center gap-2 text-sm">
            <span className="shrink-0 text-slate-500">Run on</span>
            <select value={deviceId} onChange={(e) => setDeviceId(e.target.value)} className={`${input} sm:w-56`}>
              <option value="">Cloud only (no device)</option>
              {active.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name}
                  {d.online ? "" : " (offline)"}
                </option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={askPlan} onChange={(e) => setAskPlan(e.target.checked)} />
            Ask me to approve the plan
          </label>
          <button type="submit" disabled={busy || !goal.trim()} className={`${btnPrimary} sm:ml-auto`}>
            {busy ? "Starting…" : "Start task"}
          </button>
        </div>
        {error && <ErrorBox>{error}</ErrorBox>}
      </form>
    </Card>
  );
}

export default function TasksPage() {
  const [tab, setTab] = useState<Tab>("active");
  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [devices, setDevices] = useState<Device[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .tasks(tab)
      .then((r) => {
        setTasks(r.tasks);
        setError(null);
      })
      .catch((err) => setError(errorText(err, "Could not load tasks.")));
  }, [tab]);

  useEffect(() => {
    load();
    api.devices().then((r) => setDevices(r.devices)).catch(() => undefined);
  }, [load]);

  const { connected } = useLiveEvents((e) => {
    if (e.type !== "task.updated") return;
    const t = e.data;
    const finished = !!t.finished_at;
    setTasks((cur) => {
      if (!cur) return cur;
      const without = cur.filter((x) => x.id !== t.id);
      const belongs = tab === "finished" ? finished : !finished;
      return belongs ? [t, ...without].sort((a, b) => b.updated_at.localeCompare(a.updated_at)) : without;
    });
  });

  useEffect(() => {
    if (connected) return;
    const timer = setInterval(load, 15_000);
    return () => clearInterval(timer);
  }, [connected, load]);

  const stopAll = async () => {
    setStopping(true);
    setNotice(null);
    try {
      const r = await api.stopAllTasks();
      setNotice(r.paused ? `Paused ${r.paused} task${r.paused === 1 ? "" : "s"}.` : "Nothing was running.");
      load();
    } catch (err) {
      setError(errorText(err, "Could not stop tasks."));
    } finally {
      setStopping(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Tasks</h1>
        <button
          onClick={stopAll}
          disabled={stopping}
          className="rounded-md bg-rose-600 px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-rose-700 disabled:opacity-50"
        >
          {stopping ? "Stopping…" : "Stop all"}
        </button>
      </div>
      {notice && <p className="text-sm text-slate-600 dark:text-slate-300">{notice}</p>}

      <NewTask
        devices={devices}
        onCreated={(t) =>
          // The live "task.updated" event may already have added it: de-duplicate by id.
          setTasks((cur) => (tab === "active" ? [t, ...(cur ?? []).filter((x) => x.id !== t.id)] : cur))
        }
      />

      <div className="flex gap-1 border-b border-slate-200 dark:border-slate-800">
        {(["active", "finished"] as Tab[]).map((t) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            className={`-mb-px border-b-2 px-3 py-2 text-sm capitalize ${tab === t ? "border-brand-600 font-medium" : "border-transparent text-slate-500"}`}
          >
            {t}
          </button>
        ))}
      </div>

      {error && <ErrorBox>{error}</ErrorBox>}
      {tasks === null ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : tasks.length === 0 ? (
        <p className="text-sm text-slate-500">{tab === "active" ? "No active tasks." : "No finished tasks yet."}</p>
      ) : (
        <ul className="divide-y divide-slate-200 rounded-xl border border-slate-200 bg-white dark:divide-slate-800 dark:border-slate-800 dark:bg-slate-900">
          {tasks.map((t) => {
            const device = devices.find((d) => d.id === t.device_id);
            return (
              <li key={t.id}>
                <Link href={`/app/tasks/${t.id}`} className="flex flex-col gap-1 px-4 py-3 hover:bg-slate-50 sm:flex-row sm:items-center sm:gap-4 dark:hover:bg-slate-800">
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-medium">{t.title || t.goal}</div>
                    <div className="truncate text-xs text-slate-500">
                      {device ? `${device.name} · ` : ""}
                      {t.usage.steps} step{t.usage.steps === 1 ? "" : "s"} · updated {fmtWhen(t.updated_at)}
                      {t.paused_reason ? ` · ${t.paused_reason}` : ""}
                    </div>
                  </div>
                  <StateBadge state={t.state} />
                </Link>
              </li>
            );
          })}
        </ul>
      )}
      <p className="text-xs text-slate-400">
        {connected ? "Live updates on." : "Live updates reconnecting — refreshing every 15 seconds."}{" "}
        <button onClick={load} className={`${btn} ml-2 py-0.5 text-xs`}>
          Refresh
        </button>
      </p>
    </div>
  );
}
