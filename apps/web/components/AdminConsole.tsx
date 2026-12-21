"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect } from "react";
import type { Me } from "@cos/api-client";

/**
 * The admin console: overview, people and their AI limits, usage, AI models, recordings, activity,
 * security, organisation settings and API access. It is what the admin sign-in
 * (password + authenticator code) opens, and only that; the workspace (chat, meetings,
 * commitments) is a Microsoft sign-in, for admins too. Every other page leads here.
 */
const SECTIONS = [
  { href: "/app/admin", label: "Overview" },
  { href: "/app/admin/people", label: "People" },
  { href: "/app/admin/usage", label: "Usage" },
  { href: "/app/admin/ai", label: "AI models" },
  { href: "/app/admin/recordings", label: "Recordings" },
  { href: "/app/admin/activity", label: "Activity" },
  { href: "/app/admin/security", label: "Security" },
  { href: "/app/admin/settings", label: "Settings" },
  { href: "/app/admin/api", label: "API access" },
] as const;

export function inAdminConsole(path: string): boolean {
  return path === "/app/admin" || path.startsWith("/app/admin/");
}

export function AdminConsole({ me, onLogout, children }: { me: Me; onLogout: () => void; children: React.ReactNode }) {
  const pathname = usePathname() ?? "";
  const router = useRouter();
  const inside = inAdminConsole(pathname);
  useEffect(() => {
    if (!inside) router.replace("/app/admin");
  }, [inside, router]);

  const active = (href: string) => (href === "/app/admin" ? pathname === href : pathname.startsWith(href));
  return (
    <div className="flex min-h-screen bg-canvas text-slate-900">
      <aside className="flex w-56 shrink-0 flex-col border-r border-line bg-white">
        <div className="flex h-14 items-center border-b border-line px-5">
          <span className="text-[15px] font-semibold tracking-tight">Chief of Staff</span>
          <span className="ml-2 rounded border border-line px-1.5 py-px text-[11px] font-medium text-slate-500">Admin</span>
        </div>
        <nav aria-label="Administration" className="flex-1 space-y-px p-3">
          {SECTIONS.map((s) => (
            <Link
              key={s.href}
              href={s.href}
              aria-current={active(s.href) ? "page" : undefined}
              className={`block rounded-md px-3 py-2 text-[14px] ${
                active(s.href) ? "bg-slate-100 font-medium text-slate-900" : "text-slate-600 hover:bg-slate-50 hover:text-slate-900"
              }`}
            >
              {s.label}
            </Link>
          ))}
        </nav>
        <div className="border-t border-line p-4 text-[13px]">
          <div className="truncate font-medium text-slate-800">{me.display_name ?? me.email}</div>
          <div className="truncate text-slate-500">{me.email}</div>
          <button onClick={onLogout} className="mt-3 text-slate-600 hover:text-slate-900 hover:underline">
            Sign out
          </button>
        </div>
      </aside>
      <main className="min-w-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-5xl px-8 py-8">{inside ? children : null}</div>
      </main>
    </div>
  );
}
