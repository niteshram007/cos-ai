"use client";

import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { AppShell } from "@/components/AppShell";
import { LiveEventsProvider } from "@/components/LiveEvents";
import { api, ApiError, desktopAction, inDesktopApp, type Me } from "@cos/api-client";
import { DesktopOnly } from "@/components/DesktopOnly";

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
        if (err instanceof ApiError && err.status === 401) {
          // In the desktop app the shell re-opens a device-bound session; elsewhere, sign in.
          if (inDesktopApp()) desktopAction("reauth");
          else router.replace("/login");
        }
      });
  }, [router]);

  const logout = useCallback(async () => {
    await api.logout().catch(() => undefined);
    router.replace("/login");
  }, [router]);

  if (!me) return (
      <div className="flex min-h-screen items-center justify-center bg-canvas text-sm text-slate-400" role="status">
        Loading…
      </div>
    );
  if (me.desktop_only) return <DesktopOnly me={me} onLogout={logout} />;
  return (
    <MeContext.Provider value={me}>
      <LiveEventsProvider>
        <AppShell me={me} onLogout={logout}>
          {children}
        </AppShell>
      </LiveEventsProvider>
    </MeContext.Provider>
  );
}

export { Card, fmtTime, fmtWhen } from "@cos/ui";
