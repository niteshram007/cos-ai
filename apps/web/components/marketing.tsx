"use client";

import Link from "next/link";
import { useEffect, useState, useSyncExternalStore } from "react";
import { api } from "@cos/api-client";
import { Orb } from "@/components/Orb";
import { detectOs, fetchManifest, OS_LABELS, type OsKey, type ReleaseManifest } from "@/lib/releases";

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
    <header className="mx-auto flex w-full max-w-6xl items-center justify-between gap-3 px-4 py-4 md:px-8">
      <Link href="/" className="flex items-center gap-2 font-semibold tracking-tight text-slate-900">
        <Orb size={22} />
        <span>Chief of Staff</span>
      </Link>
      <nav className="flex items-center gap-1 text-sm sm:gap-3">
        <Link href="/download" className="rounded-lg px-2 py-1.5 text-slate-600 hover:bg-black/[0.04] hover:text-slate-900">
          Download
        </Link>
        {signedIn ? (
          <Link href="/app" className="rounded-lg bg-slate-900 px-3 py-1.5 font-medium text-white hover:bg-slate-700">
            Open Chief of Staff
          </Link>
        ) : (
          <Link
            href="/login"
            className="rounded-lg border border-line-strong bg-white px-3 py-1.5 hover:bg-slate-50"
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
    <footer className="mx-auto w-full max-w-6xl border-t border-line px-4 py-8 text-xs text-slate-500 md:px-8">
      <div className="flex flex-col justify-between gap-2 sm:flex-row">
        <span>Chief of Staff · Mindteck · for authorised employees</span>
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

const noopSubscribe = () => () => undefined;

/** The visitor's OS (null on the server, on iOS, or when unknown). */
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
    "inline-flex items-center justify-center gap-2 rounded-md bg-slate-900 px-5 py-3 text-sm font-medium text-white transition hover:bg-slate-700";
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
