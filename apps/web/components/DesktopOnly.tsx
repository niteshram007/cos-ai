"use client";

import Link from "next/link";
import type { Me } from "@cos/api-client";
import { Orb } from "@/components/Orb";

/** Members reach Chief of Staff only through the desktop app; the website is for admins. */
export function DesktopOnly({ me, onLogout }: { me: Me; onLogout: () => void }) {
  return (
    <main className="flex min-h-screen items-center justify-center bg-canvas px-4 py-10">
      <div className="w-full max-w-md rounded-lg border border-line bg-white p-8 text-center shadow-sm">
        <div className="mb-5 flex justify-center">
          <Orb size={48} />
        </div>
        <h1 className="text-xl font-semibold tracking-tight text-slate-900">Chief of Staff lives in the desktop app</h1>
        <p className="mt-3 text-sm text-slate-500">
          Conversations, memory, documents and tasks run in the Chief of Staff app on your computer. Install it and sign in with{" "}
          <span className="font-medium text-slate-800">{me.email}</span> and your password.
        </p>
        <Link
          href="/download"
          className="mt-6 inline-flex w-full items-center justify-center rounded-md bg-slate-900 px-4 py-2.5 text-sm font-medium text-white transition hover:bg-slate-700"
        >
          Download the app
        </Link>
        <button onClick={onLogout} className="mt-4 text-[13px] text-slate-500 hover:text-slate-800">
          Sign out
        </button>
      </div>
    </main>
  );
}
