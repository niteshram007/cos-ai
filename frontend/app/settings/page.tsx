"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Authed, Card } from "@/components/Authed";
import { api, ApiError, type SourceStatus } from "@/lib/api";

type Check = { status: "idle" | "running" | "ok" | "error"; detail?: string };

const LABELS: Record<"mail" | "calendar", string> = { mail: "Outlook mail", calendar: "Outlook calendar" };

function Badge({ ok, children }: { ok: boolean; children: React.ReactNode }) {
  return (
    <span
      className={`rounded px-2 py-0.5 text-xs ${ok ? "bg-emerald-100 text-emerald-800" : "bg-slate-200 text-slate-600 dark:bg-slate-800 dark:text-slate-300"}`}
    >
      {children}
    </span>
  );
}

function Sources() {
  const [sources, setSources] = useState<Record<"mail" | "calendar", SourceStatus> | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const load = useCallback(() => api.sources().then((r) => setSources(r.sources)).catch(() => undefined), []);
  useEffect(() => {
    load();
    const t = setInterval(load, 10_000);
    return () => clearInterval(t);
  }, [load]);

  const act = async (key: string, fn: () => Promise<unknown>, done: string) => {
    setBusy(key);
    setMessage(null);
    try {
      await fn();
      setMessage(done);
      setTimeout(load, 2_000);
    } catch (err) {
      setMessage(err instanceof ApiError ? `Failed (${err.status})` : "Failed");
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card
      title="Data sources"
      action={
        <button
          onClick={() => act("connect", api.connectMicrosoft, "Connecting — the first sync runs in the background.")}
          disabled={busy !== null}
          className="rounded-md bg-brand-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50"
        >
          {sources?.mail.connected ? "Reconnect Microsoft 365" : "Connect Microsoft 365"}
        </button>
      }
    >
      {message && <p className="mb-3 text-sm text-slate-600 dark:text-slate-300">{message}</p>}
      <ul className="divide-y divide-slate-200 dark:divide-slate-800">
        {(["mail", "calendar"] as const).map((key) => {
          const s = sources?.[key];
          return (
            <li key={key} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <div className="font-medium">{LABELS[key]}</div>
                <div className="mt-1 flex flex-wrap gap-1.5">
                  <Badge ok={!!s?.connected}>{s?.connected ? "Connected" : "Not connected"}</Badge>
                  {s?.connected && <Badge ok={s.backfill_complete}>{s.backfill_complete ? "Synced" : "Syncing"}</Badge>}
                  {s?.connected && <Badge ok={s.realtime}>{s.realtime ? "Real-time" : "Polling (20 min)"}</Badge>}
                </div>
                <div className="mt-1 text-xs text-slate-500">
                  {s ? `${s.items.toLocaleString()} items` : "—"}
                  {s?.last_synced_at && ` · last sync ${new Date(s.last_synced_at).toLocaleString()}`}
                </div>
                {s?.errors.map((e) => (
                  <div key={e} className="mt-1 text-xs break-all text-rose-700">
                    {e}
                  </div>
                ))}
              </div>
              {s?.connected && (
                <button
                  onClick={() => act(key, () => api.syncNow(key), "Sync queued.")}
                  disabled={busy !== null}
                  className="self-start rounded-md border border-slate-300 px-3 py-1 text-sm hover:bg-slate-100 disabled:opacity-50 sm:self-center dark:border-slate-700 dark:hover:bg-slate-900"
                >
                  Sync now
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}

function TimezoneCard() {
  const zones = useMemo(() => {
    try {
      return (Intl as unknown as { supportedValuesOf: (k: string) => string[] }).supportedValuesOf("timeZone");
    } catch {
      return [api.browserTz()];
    }
  }, []);
  const [current, setCurrent] = useState<string | null>(null);
  const [value, setValue] = useState<string>(api.browserTz());
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    api.sources().then((r) => {
      setCurrent(r.timezone);
      setValue(r.timezone === "UTC" ? api.browserTz() : r.timezone);
    });
  }, []);

  return (
    <Card title="Time zone">
      <p className="mb-3 text-sm text-slate-500">
        Used for briefs and when the assistant talks about times. Currently: {current ?? "…"}
      </p>
      <div className="flex flex-col gap-2 sm:flex-row">
        <select
          value={value}
          onChange={(e) => {
            setValue(e.target.value);
            setSaved(false);
          }}
          className="rounded-md border border-slate-300 bg-white px-2 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-950"
        >
          {zones.map((z) => (
            <option key={z}>{z}</option>
          ))}
        </select>
        <button
          onClick={async () => {
            const r = await api.setTimezone(value);
            setCurrent(r.timezone);
            setSaved(true);
          }}
          className="rounded-md border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-900"
        >
          Save
        </button>
        {saved && <span className="self-center text-xs text-emerald-700">Saved</span>}
      </div>
    </Card>
  );
}

function ConnectionChecks() {
  const [checks, setChecks] = useState<Record<"delegated" | "app", Check>>({
    delegated: { status: "idle" },
    app: { status: "idle" },
  });
  const run = async (key: "delegated" | "app") => {
    setChecks((c) => ({ ...c, [key]: { status: "running" } }));
    try {
      const res = key === "delegated" ? await api.graphDelegated() : await api.graphApp();
      const user = res.user as { displayName?: string } | undefined;
      setChecks((c) => ({ ...c, [key]: { status: "ok", detail: `Graph returned ${user?.displayName ?? "user"}` } }));
    } catch (err) {
      const detail = err instanceof ApiError ? JSON.stringify(err.detail) : String(err);
      setChecks((c) => ({ ...c, [key]: { status: "error", detail } }));
    }
  };
  const rows: { key: "delegated" | "app"; label: string; hint: string }[] = [
    { key: "delegated", label: "Delegated access (as you)", hint: "GET /me with your signed-in token." },
    { key: "app", label: "Application access (background sync)", hint: "GET /users/{id} with the app token." },
  ];
  return (
    <Card title="Microsoft Graph connection checks">
      <ul className="divide-y divide-slate-200 dark:divide-slate-800">
        {rows.map(({ key, label, hint }) => (
          <li key={key} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <div className="font-medium">{label}</div>
              <div className="text-xs text-slate-500">{hint}</div>
              {checks[key].detail && <div className="mt-1 text-xs break-all text-slate-500">{checks[key].detail}</div>}
            </div>
            <div className="flex items-center gap-2">
              <Badge ok={checks[key].status === "ok"}>{checks[key].status}</Badge>
              <button
                onClick={() => run(key)}
                disabled={checks[key].status === "running"}
                className="rounded-md border border-slate-300 px-3 py-1 text-sm hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:hover:bg-slate-900"
              >
                Run
              </button>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

export default function SettingsPage() {
  return (
    <Authed>
      <h1 className="mb-6 text-2xl font-semibold">Settings</h1>
      <div className="grid grid-cols-1 gap-6">
        <Sources />
        <TimezoneCard />
        <ConnectionChecks />
      </div>
    </Authed>
  );
}
