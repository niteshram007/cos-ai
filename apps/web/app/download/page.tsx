"use client";

import { useEffect, useState } from "react";
import { DownloadIcon, PublicFooter, PublicHeader, useDetectedOs } from "@/components/marketing";
import { fetchManifest, OS_FORMATS, OS_LABELS, type OsKey, type ReleaseManifest } from "@/lib/releases";

const ORDER: OsKey[] = ["macos", "windows", "linux", "android"];

export default function DownloadPage() {
  const os = useDetectedOs();
  const [manifest, setManifest] = useState<ReleaseManifest | null>(null);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    fetchManifest().then((m) => {
      setManifest(m);
      setLoaded(true);
    });
  }, []);

  const ordered = os ? [os, ...ORDER.filter((o) => o !== os)] : ORDER;

  return (
    <div className="flex min-h-screen flex-col">
      <PublicHeader />
      <main className="mx-auto w-full max-w-4xl flex-1 px-4 py-10 md:px-8">
        <h1 className="text-2xl font-semibold sm:text-3xl">Download Chief of Staff</h1>
        <p className="mt-2 text-sm text-slate-500">
          {manifest && manifest.version !== "0.0.0" ? `Version ${manifest.version}. ` : ""}
          {manifest?.notes ?? (loaded ? "Release information is unavailable right now." : "Loading…")}
        </p>

        <div className="mt-8 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {ordered.map((key) => {
            const release = manifest?.platforms?.[key] ?? null;
            const recommended = key === os;
            return (
              <div
                key={key}
                className={`flex flex-col rounded-md border bg-white p-5 ${recommended ? "border-brand-400 ring-3 ring-brand-500/10" : "border-line"}`}
              >
                <div className="flex items-center justify-between gap-2">
                  <h2 className="font-semibold">{OS_LABELS[key]}</h2>
                  {recommended && <span className="text-[11px] text-brand-700 dark:text-brand-100">Your system</span>}
                </div>
                <p className="mt-1 text-xs text-slate-500">{OS_FORMATS[key]}</p>
                <div className="mt-5 flex-1" />
                {release?.url ? (
                  <>
                    <a
                      href={release.url}
                      className="inline-flex items-center justify-center gap-2 rounded-md bg-slate-900 px-4 py-2.5 text-sm font-medium text-white transition hover:bg-slate-700"
                    >
                      <DownloadIcon /> {release.label ?? "Download"}
                    </a>
                    {release.size && <p className="mt-1 text-center text-[11px] text-slate-400">{release.size}</p>}
                    {release.sha256 && (
                      <p className="mt-1 break-all text-center font-mono text-[10px] text-slate-400" title="SHA-256 of the file">
                        SHA-256 {release.sha256}
                      </p>
                    )}
                    {release.alternates?.map((alt) => (
                      <a key={alt.url} href={alt.url} className="mt-2 text-center text-xs text-brand-700 hover:underline dark:text-brand-100">
                        {alt.label}
                      </a>
                    ))}
                  </>
                ) : (
                  <span className="inline-flex items-center justify-center rounded-lg border border-dashed border-line-strong px-4 py-2.5 text-sm text-slate-500">
                    Coming soon
                  </span>
                )}
              </div>
            );
          })}
        </div>

        <section className="mt-10 rounded-md border border-line bg-white p-5 text-sm">
          <h2 className="font-semibold">After installing</h2>
          <ol className="mt-2 list-decimal space-y-1 pl-5 text-slate-600 dark:text-slate-300">
            <li>Open Chief of Staff and sign in with your work account.</li>
            <li>The app pairs itself to your account; you can see and revoke it under Devices.</li>
            <li>Choose which folders and tools the local agent may use, and how much it may do on its own.</li>
          </ol>
          <h2 className="mt-5 font-semibold">Android</h2>
          <p className="mt-2 text-slate-600 dark:text-slate-300">
            Open the download on the phone. Android asks once to allow installing apps from your browser: allow it, install, then
            sign in with your work account. The phone appears under Devices like a computer does.
          </p>
          <p className="mt-3 text-xs text-slate-500">
            iOS and Wear OS apps are coming later. Every build is code-signed; verify checksums
            against the release notes.
          </p>
        </section>
      </main>
      <PublicFooter />
    </div>
  );
}
