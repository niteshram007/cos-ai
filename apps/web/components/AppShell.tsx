"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, type Me, type Notification } from "@cos/api-client";
import { useLiveRefresh } from "@/components/LiveEvents";

const NAV: { href: string; label: string }[] = [
  { href: "/app", label: "Today" },
  { href: "/app/ask", label: "Ask" },
  { href: "/app/tasks", label: "Tasks" },
  { href: "/app/meetings", label: "Meetings" },
  { href: "/app/commitments", label: "Commitments" },
  { href: "/app/approvals", label: "Approvals" },
  { href: "/app/devices", label: "Devices" },
  { href: "/app/settings", label: "Settings" },
];

const POLL_MS = 60_000;

function Bell({ notifications, onOpen, onMarkAll }: {
  notifications: Notification[];
  onOpen: () => void;
  onMarkAll: () => void;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const unread = notifications.filter((n) => !n.read).length;

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  return (
    <div ref={ref} className="relative">
      <button
        onClick={() => {
          setOpen((o) => !o);
          if (!open) onOpen();
        }}
        aria-label={`Notifications${unread ? ` (${unread} unread)` : ""}`}
        className="relative rounded-md p-1.5 hover:bg-slate-100 dark:hover:bg-slate-900"
      >
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
          <path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" />
          <path d="M13.7 21a2 2 0 0 1-3.4 0" />
        </svg>
        {unread > 0 && (
          <span className="absolute -top-0.5 -right-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-rose-600 px-1 text-[10px] font-medium text-white">
            {unread > 9 ? "9+" : unread}
          </span>
        )}
      </button>
      {open && (
        <div className="absolute right-0 z-20 mt-2 w-80 max-w-[calc(100vw-2rem)] rounded-xl border border-slate-200 bg-white shadow-lg dark:border-slate-800 dark:bg-slate-900">
          <div className="flex items-center justify-between border-b border-slate-200 px-3 py-2 dark:border-slate-800">
            <span className="text-sm font-semibold">Notifications</span>
            {unread > 0 && (
              <button onClick={onMarkAll} className="text-xs text-brand-700 hover:underline dark:text-brand-100">
                Mark all read
              </button>
            )}
          </div>
          <ul className="max-h-96 divide-y divide-slate-100 overflow-y-auto dark:divide-slate-800">
            {notifications.length === 0 && <li className="px-3 py-4 text-sm text-slate-500">Nothing yet.</li>}
            {notifications.map((n) => {
              const inner = (
                <>
                  <div className="flex items-start gap-2">
                    {!n.read && <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-brand-600" aria-label="Unread" />}
                    <div className="min-w-0">
                      <div className="truncate text-sm font-medium">{n.title}</div>
                      {n.body && <div className="line-clamp-2 text-xs text-slate-500">{n.body}</div>}
                      <div className="mt-0.5 text-[10px] text-slate-400">{new Date(n.created_at).toLocaleString()}</div>
                    </div>
                  </div>
                </>
              );
              const internal = n.link?.startsWith("/");
              return (
                <li key={n.id} className="px-3 py-2 hover:bg-slate-50 dark:hover:bg-slate-800">
                  {n.link ? (
                    internal ? (
                      <Link href={n.link} onClick={() => setOpen(false)} className="block">
                        {inner}
                      </Link>
                    ) : (
                      <a href={n.link} target="_blank" rel="noreferrer" className="block">
                        {inner}
                      </a>
                    )
                  ) : (
                    inner
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}

export function AppShell({
  me,
  onLogout,
  children,
}: {
  me: Me;
  onLogout: () => void;
  children: React.ReactNode;
}) {
  const pathname = usePathname();
  const [notifications, setNotifications] = useState<Notification[]>([]);
  const [pending, setPending] = useState(0);

  const poll = useCallback(() => {
    api.notifications(false).then((r) => setNotifications(r.notifications)).catch(() => undefined);
    api.approvals("pending").then((r) => setPending(r.approvals.length)).catch(() => undefined);
  }, []);

  useEffect(() => {
    poll();
    const t = setInterval(poll, POLL_MS);
    return () => clearInterval(t);
  }, [poll, pathname]);

  // Pushed notifications and approvals update the bell and badge immediately.
  const { connected } = useLiveRefresh(
    poll,
    (e) => e.type === "notification" || e.type === "approval.created",
  );

  const markAll = async () => {
    await api.markNotificationsRead().catch(() => undefined);
    poll();
  };

  const isActive = (href: string) => (href === "/app" ? pathname === "/app" : pathname.startsWith(href));

  return (
    <div className="mx-auto flex min-h-screen max-w-6xl flex-col md:flex-row">
      <aside className="border-b border-slate-200 px-4 py-4 md:w-56 md:border-r md:border-b-0 dark:border-slate-800">
        <div className="mb-4 flex items-center justify-between gap-2">
          <Link href="/app" className="flex items-center gap-2 text-lg font-semibold text-brand-700 dark:text-brand-100">
            Chief of Staff
            <span
              className={`h-2 w-2 rounded-full ${connected ? "bg-emerald-500" : "bg-slate-300 dark:bg-slate-700"}`}
              title={connected ? "Live updates connected" : "Live updates reconnecting (polling)"}
              aria-label={connected ? "Live" : "Offline"}
            />
          </Link>
          <div className="flex items-center gap-1">
            <Bell notifications={notifications} onOpen={poll} onMarkAll={markAll} />
            <button
              onClick={onLogout}
              className="rounded-md px-2 py-1 text-xs text-slate-500 hover:bg-slate-100 md:hidden dark:hover:bg-slate-900"
            >
              Sign out
            </button>
          </div>
        </div>
        <nav className="flex gap-1 overflow-x-auto md:flex-col">
          {NAV.map((item) => (
            <Link
              key={item.href}
              href={item.href}
              className={`flex items-center justify-between gap-2 rounded-md px-3 py-2 text-sm whitespace-nowrap ${isActive(item.href) ? "bg-brand-50 font-medium text-brand-700 dark:bg-slate-800 dark:text-brand-100" : "hover:bg-slate-100 dark:hover:bg-slate-900"}`}
            >
              {item.label}
              {item.href === "/app/approvals" && pending > 0 && (
                <span className="rounded-full bg-amber-500 px-1.5 text-[10px] font-medium text-white">{pending}</span>
              )}
            </Link>
          ))}
        </nav>
        <div className="mt-6 hidden text-xs text-slate-500 md:block">
          <div className="truncate">{me.display_name ?? me.email}</div>
          <button onClick={onLogout} className="mt-1 underline hover:text-slate-700">
            Sign out
          </button>
        </div>
      </aside>
      <main className="min-w-0 flex-1 px-4 py-6 md:px-8">{children}</main>
    </div>
  );
}
