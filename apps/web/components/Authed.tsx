"use client";

import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { AppShell } from "@/components/AppShell";
import { LiveEventsProvider } from "@/components/LiveEvents";
import { AdminConsole, inAdminConsole } from "@/components/AdminConsole";
import { api, ApiError, desktopAction, inDesktopApp, onMfaSetupRequired, type Me } from "@cos/api-client";
import { DesktopOnly } from "@/components/DesktopOnly";
import { IdleSignOut } from "@/components/IdleSignOut";
import { MfaSetupGate } from "@/components/MfaSetupGate";
import { ReauthProvider } from "@/components/Reauth";

const MeContext = createContext<Me | null>(null);
const SessionContext = createContext<{ refresh: () => Promise<void>; logout: () => Promise<void> } | null>(null);

export function useMe(): Me {
  const me = useContext(MeContext);
  if (!me) throw new Error("useMe must be used inside <Authed>");
  return me;
}

/** Re-read /auth/me (e.g. after turning two-step verification on or off) and sign out. */
export function useSession(): { refresh: () => Promise<void>; logout: () => Promise<void> } {
  const ctx = useContext(SessionContext);
  if (!ctx) throw new Error("useSession must be used inside <Authed>");
  return ctx;
}

/** Loads the signed-in principal (redirecting to /login on 401) and renders the app shell. */
export function Authed({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);

  const refresh = useCallback(
    () =>
      api
        .me()
        .then(setMe)
        .catch((err) => {
          if (err instanceof ApiError && err.status === 401) {
            // In the desktop app the shell re-opens a device-bound session; elsewhere, sign in.
            if (inDesktopApp()) desktopAction("reauth");
            else router.replace("/login");
          }
        }),
    [router],
  );

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // Any call refused with "mfa_setup_required" switches to the mandatory set-up screen.
  useEffect(
    () => onMfaSetupRequired(() => setMe((m) => (m && !m.mfa_setup_required ? { ...m, mfa_setup_required: true } : m))),
    [],
  );

  const pathname = usePathname() ?? "";
  const logout = useCallback(async () => {
    await api.logout().catch(() => undefined);
    router.replace("/login");
  }, [router]);

  if (!me) return (
      <div className="flex min-h-screen items-center justify-center bg-canvas text-sm text-slate-400" role="status">
        Loading…
      </div>
    );

  // Desktop app sessions are kept by the app itself; only web sessions sign out when idle.
  const idle = me.client !== "desktop" && !inDesktopApp() && (me.idle_minutes ?? 0) > 0;
  // In a browser, admins see the admin console on /app/admin pages and the workspace everywhere else.
  const adminConsole = me.role === "admin" && me.client !== "desktop" && !inDesktopApp() && inAdminConsole(pathname);
  return (
    <MeContext.Provider value={me}>
      <SessionContext.Provider value={{ refresh, logout }}>
        <ReauthProvider onLogout={logout}>
          {idle && <IdleSignOut minutes={me.idle_minutes ?? 0} />}
          {me.desktop_only ? (
            <DesktopOnly me={me} onLogout={logout} />
          ) : me.mfa_setup_required ? (
            <MfaSetupGate me={me} onDone={refresh} onLogout={logout} />
          ) : adminConsole ? (
            <AdminConsole me={me} onLogout={logout}>
              {children}
            </AdminConsole>
          ) : (
            <LiveEventsProvider>
              <AppShell me={me} onLogout={logout}>
                {children}
              </AppShell>
            </LiveEventsProvider>
          )}
        </ReauthProvider>
      </SessionContext.Provider>
    </MeContext.Provider>
  );
}

export { Card, fmtTime, fmtWhen } from "@cos/ui";
