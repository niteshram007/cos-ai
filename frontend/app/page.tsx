"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { AppShell } from "@/components/AppShell";
import { api, ApiError, type Me } from "@/lib/api";

type CheckState = { status: "idle" | "running" | "ok" | "error"; detail?: string };

function greeting(now: Date) {
  const h = now.getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

function CheckRow({
  label,
  hint,
  state,
  onRun,
}: {
  label: string;
  hint: string;
  state: CheckState;
  onRun: () => void;
}) {
  const badge = {
    idle: "bg-slate-200 text-slate-600 dark:bg-slate-800 dark:text-slate-300",
    running: "bg-amber-100 text-amber-800",
    ok: "bg-emerald-100 text-emerald-800",
    error: "bg-rose-100 text-rose-800",
  }[state.status];
  return (
    <li className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between">
      <div>
        <div className="font-medium">{label}</div>
        <div className="text-xs text-slate-500">{hint}</div>
        {state.detail && <div className="mt-1 text-xs break-all text-slate-500">{state.detail}</div>}
      </div>
      <div className="flex items-center gap-2">
        <span className={`rounded px-2 py-0.5 text-xs ${badge}`}>{state.status}</span>
        <button
          onClick={onRun}
          disabled={state.status === "running"}
          className="rounded-md border border-slate-300 px-3 py-1 text-sm hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:hover:bg-slate-900"
        >
          Run
        </button>
      </div>
    </li>
  );
}

export default function TodayPage() {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  const [checks, setChecks] = useState<Record<string, CheckState>>({
    delegated: { status: "idle" },
    app: { status: "idle" },
  });
  const [webhook, setWebhook] = useState<Record<string, string> | null>(null);

  useEffect(() => {
    api
      .me()
      .then(setMe)
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) router.replace("/login");
      });
  }, [router]);

  useEffect(() => {
    if (me) api.webhookConfig().then(setWebhook).catch(() => setWebhook(null));
  }, [me]);

  const run = useCallback(async (key: "delegated" | "app") => {
    setChecks((c) => ({ ...c, [key]: { status: "running" } }));
    try {
      const res = key === "delegated" ? await api.graphDelegated() : await api.graphApp();
      const user = res.user as { displayName?: string } | undefined;
      setChecks((c) => ({ ...c, [key]: { status: "ok", detail: `Graph returned ${user?.displayName ?? "user"}` } }));
    } catch (err) {
      const detail = err instanceof ApiError ? JSON.stringify(err.detail) : String(err);
      setChecks((c) => ({ ...c, [key]: { status: "error", detail } }));
    }
  }, []);

  const logout = useCallback(async () => {
    await api.logout().catch(() => undefined);
    router.replace("/login");
  }, [router]);

  if (!me) {
    return <div className="p-8 text-sm text-slate-500">Loading…</div>;
  }

  const firstName = (me.display_name ?? me.email).split(" ")[0];

  return (
    <AppShell me={me} onLogout={logout}>
      <h1 className="text-2xl font-semibold">
        {greeting(new Date())}, {firstName}
      </h1>
      <p className="mt-1 text-sm text-slate-500">
        Your daily brief appears here once mail and calendar ingestion is live (Phase 1).
      </p>

      <section className="mt-8 rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
        <h2 className="text-base font-semibold">Microsoft 365 connection</h2>
        <ul className="mt-2 divide-y divide-slate-200 dark:divide-slate-800">
          <CheckRow
            label="Delegated access (as you)"
            hint="GET /me with your signed-in token — used for actions taken on your behalf."
            state={checks.delegated}
            onRun={() => run("delegated")}
          />
          <CheckRow
            label="Application access (background sync)"
            hint="GET /users/{id} with the app token — used by background ingestion."
            state={checks.app}
            onRun={() => run("app")}
          />
        </ul>
        {webhook && (
          <div className="mt-4 rounded-md bg-slate-50 p-3 text-xs text-slate-600 dark:bg-slate-950 dark:text-slate-400">
            <div>Webhook: {webhook.notification_url}</div>
            <div>Lifecycle: {webhook.lifecycle_url}</div>
          </div>
        )}
      </section>
    </AppShell>
  );
}
