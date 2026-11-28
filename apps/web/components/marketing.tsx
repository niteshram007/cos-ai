"use client";

import Link from "next/link";
import { useEffect, useState, useSyncExternalStore } from "react";
import { api } from "@cos/api-client";
import { detectOs, fetchManifest, OS_LABELS, type OsKey, type ReleaseManifest } from "@/lib/releases";

/** Top bar for public pages; shows "Open dashboard" when a session already exists. */
export function PublicHeader() {
  const [signedIn, setSignedIn] = useState(false);
  useEffect(() => {
    api
      .me()
      .then(() => setSignedIn(true))
      .catch(() => setSignedIn(false));
  }, []);
  return (
    <header className="mx-auto flex w-full max-w-6xl items-center justify-between gap-3 px-4 py-4 md:px-8">
      <Link href="/" className="flex items-center gap-2 font-semibold text-brand-700 dark:text-brand-100">
        <Logo />
        <span>Chief of Staff</span>
      </Link>
      <nav className="flex items-center gap-1 text-sm sm:gap-3">
        <Link href="/download" className="rounded-md px-2 py-1.5 hover:bg-slate-100 dark:hover:bg-slate-900">
          Download
        </Link>
        {signedIn ? (
          <Link href="/app" className="rounded-md bg-brand-600 px-3 py-1.5 font-medium text-white hover:bg-brand-700">
            Open dashboard
          </Link>
        ) : (
          <Link
            href="/login"
            className="rounded-md border border-slate-300 px-3 py-1.5 hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-900"
          >
            Sign in
          </Link>
        )}
      </nav>
    </header>
  );
}

export function PublicFooter() {
  return (
    <footer className="mx-auto w-full max-w-6xl border-t border-slate-200 px-4 py-8 text-xs text-slate-500 md:px-8 dark:border-slate-800">
      <div className="flex flex-col justify-between gap-2 sm:flex-row">
        <span>Chief of Staff · private beta · access is limited to approved accounts</span>
        <span className="flex gap-4">
          <Link href="/download" className="hover:underline">
            Download
          </Link>
          <Link href="/login" className="hover:underline">
            Sign in
          </Link>
        </span>
      </div>
    </footer>
  );
}

export function Logo({ size = 22 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="8" className="fill-brand-600" />
      <circle cx="16" cy="16" r="5" fill="none" stroke="white" strokeWidth="2.5" />
      <path d="M16 4v5M16 23v5M4 16h5M23 16h5" stroke="white" strokeWidth="2.5" strokeLinecap="round" />
    </svg>
  );
}

const noopSubscribe = () => () => undefined;

/** The visitor's desktop OS (null on the server, on mobile, or when unknown). */
export function useDetectedOs(): OsKey | null {
  return useSyncExternalStore(noopSubscribe, detectOs, () => null);
}

/** OS-detecting primary download button; falls back to the downloads page. */
export function DownloadButton({ className = "" }: { className?: string }) {
  const os = useDetectedOs();
  const [manifest, setManifest] = useState<ReleaseManifest | null>(null);
  useEffect(() => {
    fetchManifest().then(setManifest);
  }, []);
  const release = os ? manifest?.platforms?.[os] : null;
  const base =
    "inline-flex items-center justify-center gap-2 rounded-lg bg-brand-600 px-5 py-3 text-sm font-medium text-white shadow-sm hover:bg-brand-700";
  if (os && release?.url) {
    return (
      <a href={release.url} className={`${base} ${className}`}>
        <DownloadIcon /> Download for {OS_LABELS[os]}
      </a>
    );
  }
  return (
    <Link href="/download" className={`${base} ${className}`}>
      <DownloadIcon /> {os ? `${OS_LABELS[os]} app — coming soon` : "Get the desktop app"}
    </Link>
  );
}

export function DownloadIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
      <path d="M12 3v12m0 0-4-4m4 4 4-4M4 19h16" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
