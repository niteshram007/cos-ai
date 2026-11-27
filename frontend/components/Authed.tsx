"use client";

import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { AppShell } from "@/components/AppShell";
import { api, ApiError, type Me } from "@/lib/api";

const MeContext = createContext<Me | null>(null);

export function useMe(): Me {
  const me = useContext(MeContext);
  if (!me) throw new Error("useMe must be used inside <Authed>");
  return me;
}

/** Loads the signed-in principal (redirecting to /login on 401) and renders the app shell. */
export function Authed({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);

  useEffect(() => {
    api
      .me()
      .then(setMe)
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) router.replace("/login");
      });
  }, [router]);

  const logout = useCallback(async () => {
    await api.logout().catch(() => undefined);
    router.replace("/login");
  }, [router]);

  if (!me) return <div className="p-8 text-sm text-slate-500">Loading…</div>;
  return (
    <MeContext.Provider value={me}>
      <AppShell me={me} onLogout={logout}>
        {children}
      </AppShell>
    </MeContext.Provider>
  );
}

export function Card({
  title,
  action,
  children,
}: {
  title: string;
  action?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section className="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 className="text-base font-semibold">{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}

export const fmtTime = (iso: string) =>
  new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

export const fmtWhen = (iso: string) => {
  const d = new Date(iso);
  const today = new Date();
  return d.toDateString() === today.toDateString()
    ? fmtTime(iso)
    : d.toLocaleDateString([], { day: "numeric", month: "short" });
};
