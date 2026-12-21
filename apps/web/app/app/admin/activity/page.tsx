"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { api, errorText, type AuditEvent, type AuditFilter } from "@cos/api-client";
import { ErrorBox, btn, input } from "@cos/ui";
import { ACTION_LABELS, downloadCsv } from "@/components/admin/console";

const PAGE = 100;
const GROUPS: [string, string][] = [
  ["", "Any action"],
  ["admin.", "Admin changes"],
  ["allowance.", "AI limits and requests"],
  ["auth.", "Sign-ins and two-step verification"],
  ["device.", "Devices"],
  ["ai_model", "AI model choices"],
];

function Activity() {
  const params = useSearchParams();
  const [scope, setScope] = useState<"access" | "all">(params.get("user") ? "all" : "access");
  const [user, setUser] = useState(params.get("user") ?? "");
  const [action, setAction] = useState("");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [events, setEvents] = useState<AuditEvent[] | null>(null);
  const [more, setMore] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const filter = useCallback(
    (before?: number): AuditFilter => ({
      scope,
      user: user.trim() || undefined,
      action: action || undefined,
      // Dates are local days; the server compares in UTC.
      since: since ? new Date(`${since}T00:00:00`).toISOString() : undefined,
      until: until ? new Date(new Date(`${until}T00:00:00`).getTime() + 86_400_000).toISOString() : undefined,
      before,
      limit: PAGE,
    }),
    [scope, user, action, since, until],
  );

  useEffect(() => {
    let live = true;
    const t = setTimeout(() => {
      api
        .adminActivity(filter())
        .then((r) => {
          if (!live) return;
          setEvents(r.events);
          setMore(r.events.length === PAGE);
          setError(null);
        })
        .catch((err) => live && setError(errorText(err, "Could not load activity.")));
    }, 250);
    return () => {
      live = false;
      clearTimeout(t);
    };
  }, [filter]);

  const loadMore = async () => {
    if (!events?.length) return;
    try {
      const r = await api.adminActivity(filter(events[events.length - 1].id));
      setEvents([...events, ...r.events]);
      setMore(r.events.length === PAGE);
    } catch (err) {
      setError(errorText(err, "Could not load more."));
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Activity</h1>
          <p className="mt-1 text-sm text-slate-600">Who did what, newest first. Entries can&apos;t be edited.</p>
        </div>
        <button
          disabled={!events?.length}
          onClick={() =>
            downloadCsv(
              "activity.csv",
              ["Time (UTC)", "Person", "Action", "Target", "Details"],
              (events ?? []).map((e) => [e.ts, e.user ?? e.actor_type, ACTION_LABELS[e.action] ?? e.action, e.target, e.details ? JSON.stringify(e.details) : ""]),
            )
          }
          className={btn}
        >
          Export shown as CSV
        </button>
      </div>
      <div className="flex flex-wrap items-end gap-2 text-sm">
        <label>
          <span className="mb-1 block text-xs text-slate-600">Show</span>
          <select value={scope} onChange={(e) => setScope(e.target.value as "access" | "all")} className={`${input} w-auto!`}>
            <option value="access">Access, devices and limits</option>
            <option value="all">Everything</option>
          </select>
        </label>
        <label>
          <span className="mb-1 block text-xs text-slate-600">Action</span>
          <select value={action} onChange={(e) => setAction(e.target.value)} className={`${input} w-auto!`}>
            {GROUPS.map(([v, l]) => (
              <option key={v} value={v}>
                {l}
              </option>
            ))}
          </select>
        </label>
        <label className="min-w-48 flex-1">
          <span className="mb-1 block text-xs text-slate-600">Person (email)</span>
          <input type="search" value={user} onChange={(e) => setUser(e.target.value)} placeholder="name@company.com" className={input} />
        </label>
        <label>
          <span className="mb-1 block text-xs text-slate-600">From</span>
          <input type="date" value={since} onChange={(e) => setSince(e.target.value)} className={`${input} w-auto!`} />
        </label>
        <label>
          <span className="mb-1 block text-xs text-slate-600">To</span>
          <input type="date" value={until} onChange={(e) => setUntil(e.target.value)} className={`${input} w-auto!`} />
        </label>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      <div className="rounded-lg border border-line bg-white">
        {!events && !error && <p className="p-4 text-sm text-slate-500">Loading…</p>}
        {events && events.length === 0 && <p className="p-4 text-sm text-slate-500">Nothing matches.</p>}
        <ul className="divide-y divide-line text-sm">
          {events?.map((e) => (
            <li key={e.id} className="flex flex-col gap-0.5 px-4 py-2 sm:flex-row sm:gap-3">
              <span className="w-40 shrink-0 text-xs text-slate-500">{new Date(e.ts).toLocaleString()}</span>
              <span className="min-w-0 break-words">
                <span className="font-medium">{e.user ?? e.actor_type}</span> {ACTION_LABELS[e.action] ?? e.action}
                {e.target && <span className="text-slate-600"> · {e.target}</span>}
              </span>
            </li>
          ))}
        </ul>
        {more && (
          <div className="border-t border-line p-3 text-center">
            <button onClick={() => void loadMore()} className={btn}>
              Show older
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

export default function ActivityPage() {
  return (
    <Suspense fallback={<p className="text-sm text-slate-500">Loading…</p>}>
      <Activity />
    </Suspense>
  );
}
