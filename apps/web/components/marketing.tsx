"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@cos/api-client";
import { Orb } from "@/components/Orb";

// Downloads are hidden for now (2026-12-21): the app is used on the web. The download page and
// desktop release files are kept; restore the links here to show them again.
const SECTIONS = [
  ["What it does", "/#capabilities"],
  ["How it helps", "/#benefits"],
  ["Security", "/#security"],
  ["FAQ", "/#faq"],
] as const;

/** Top bar for public pages; shows "Open Chief of Staff" when a session already exists. */
export function PublicHeader() {
  const [signedIn, setSignedIn] = useState(false);
  useEffect(() => {
    api
      .me()
      .then(() => setSignedIn(true))
      .catch(() => setSignedIn(false));
  }, []);
  return (
    <header className="sticky top-0 z-30 border-b border-line bg-white/90 backdrop-blur">
      <div className="mx-auto flex w-full max-w-6xl items-center justify-between gap-3 px-4 py-3.5 md:px-8">
        <Link href="/" className="flex items-center gap-2.5 font-semibold tracking-tight text-slate-900">
          <Orb size={24} />
          <span className="flex flex-col leading-tight">
            <span>Chief of Staff</span>
            <span className="text-[11px] font-medium text-slate-500">by Mindteck</span>
          </span>
        </Link>
        <nav className="flex items-center gap-1 text-[14px] sm:gap-2">
          {SECTIONS.map(([label, href]) => (
            <a key={href} href={href} className="hidden rounded-md px-2.5 py-1.5 text-slate-600 hover:bg-black/[0.04] hover:text-slate-900 md:inline-block">
              {label}
            </a>
          ))}
          {signedIn ? (
            <Link href="/app" className="ml-1 rounded-md bg-brand-700 px-3.5 py-1.5 font-medium text-white hover:bg-brand-800">
              Open Chief of Staff
            </Link>
          ) : (
            <Link href="/login" className="ml-1 rounded-md bg-brand-700 px-3.5 py-1.5 font-medium text-white hover:bg-brand-800">
              Sign in
            </Link>
          )}
        </nav>
      </div>
    </header>
  );
}

export function PublicFooter() {
  return (
    <footer className="border-t border-line bg-white">
      <div className="mx-auto grid w-full max-w-6xl gap-8 px-4 py-10 text-[13.5px] md:grid-cols-[1.4fr_1fr_1fr] md:px-8">
        <div>
          <div className="flex items-center gap-2 font-semibold text-slate-900">
            <Orb size={20} />
            Chief of Staff
          </div>
          <p className="mt-2 max-w-sm text-slate-500">
            Mindteck&rsquo;s AI assistant for mail, meetings and commitments. For authorised Mindteck employees; access is managed by your
            administrator.
          </p>
        </div>
        <div>
          <p className="font-semibold text-slate-900">Product</p>
          <ul className="mt-2 space-y-1.5 text-slate-600">
            {SECTIONS.map(([label, href]) => (
              <li key={href}>
                <a href={href} className="hover:text-slate-900 hover:underline">
                  {label}
                </a>
              </li>
            ))}
          </ul>
        </div>
        <div>
          <p className="font-semibold text-slate-900">Access</p>
          <ul className="mt-2 space-y-1.5 text-slate-600">
            <li>
              <Link href="/login" className="hover:text-slate-900 hover:underline">
                Sign in
              </Link>
            </li>
          </ul>
        </div>
      </div>
      <div className="border-t border-line">
        <p className="mx-auto max-w-6xl px-4 py-4 text-[12px] text-slate-400 md:px-8">© {new Date().getFullYear()} Mindteck. Internal use only.</p>
      </div>
    </footer>
  );
}
