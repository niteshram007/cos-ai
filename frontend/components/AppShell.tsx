"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { Me } from "@/lib/api";

const NAV: { href: string; label: string; phase?: string }[] = [
  { href: "/", label: "Today" },
  { href: "/chat", label: "Ask", phase: "Phase 1" },
  { href: "/meetings", label: "Meetings", phase: "Phase 2" },
  { href: "/commitments", label: "Commitments", phase: "Phase 3" },
  { href: "/approvals", label: "Approvals", phase: "Phase 4" },
  { href: "/settings", label: "Settings", phase: "Phase 1" },
];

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
  return (
    <div className="mx-auto flex min-h-screen max-w-6xl flex-col md:flex-row">
      <aside className="border-b border-slate-200 px-4 py-4 md:w-56 md:border-r md:border-b-0 dark:border-slate-800">
        <div className="mb-4 text-lg font-semibold text-brand-700 dark:text-brand-100">
          Chief of Staff
        </div>
        <nav className="flex gap-1 overflow-x-auto md:flex-col">
          {NAV.map((item) => {
            const active = pathname === item.href;
            const enabled = !item.phase;
            const base = "flex items-center justify-between rounded-md px-3 py-2 text-sm whitespace-nowrap";
            if (!enabled) {
              return (
                <span key={item.href} className={`${base} cursor-not-allowed text-slate-400`}>
                  {item.label}
                  <span className="ml-2 rounded bg-slate-200 px-1.5 text-[10px] text-slate-500 dark:bg-slate-800">
                    {item.phase}
                  </span>
                </span>
              );
            }
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`${base} ${active ? "bg-brand-50 font-medium text-brand-700 dark:bg-slate-800 dark:text-brand-100" : "hover:bg-slate-100 dark:hover:bg-slate-900"}`}
              >
                {item.label}
              </Link>
            );
          })}
        </nav>
        <div className="mt-6 hidden text-xs text-slate-500 md:block">
          <div className="truncate">{me.display_name ?? me.email}</div>
          <button onClick={onLogout} className="mt-1 underline hover:text-slate-700">
            Sign out
          </button>
        </div>
      </aside>
      <main className="flex-1 px-4 py-6 md:px-8">{children}</main>
    </div>
  );
}
