"use client";

import { useEffect, useState } from "react";
import { desktopAction, desktopAppVersion, inDesktopApp } from "@cos/api-client";
import { IconX } from "@/components/icons";

const DISMISSED_KEY = "cos.desktopUpdateDismissed";
const CHECK_EVERY_MS = 6 * 60 * 60 * 1000;

/** "0.5.10" > "0.5.9": numeric parts compared in order (a leading "v" and any "-beta" are ignored). */
export function newerVersion(latest: string, current: string): boolean {
  const parts = (v: string) =>
    v
      .trim()
      .replace(/^v/i, "")
      .split(/[-+]/)[0]
      .split(".")
      .map((p) => Number.parseInt(p, 10) || 0);
  const a = parts(latest);
  const b = parts(current);
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const d = (a[i] ?? 0) - (b[i] ?? 0);
    if (d !== 0) return d > 0;
  }
  return false;
}

function readDismissed(): string | null {
  try {
    return localStorage.getItem(DISMISSED_KEY);
  } catch {
    return null;
  }
}

/**
 * Inside the desktop app: a slim bar when a newer desktop version is published. "Update now"
 * asks the shell (navigation to /__desktop/update) to download it, replace the app and restart;
 * older shells ignore the unknown action. Never shown in a normal browser.
 */
export function DesktopUpdateBanner() {
  const [latest, setLatest] = useState<string | null>(null);

  useEffect(() => {
    if (!inDesktopApp()) return;
    const current = desktopAppVersion();
    if (!current) return;
    let stopped = false;
    const check = async () => {
      try {
        const res = await fetch("/releases/desktop/latest.json", { cache: "no-store", credentials: "same-origin" });
        if (!res.ok) return;
        const data = (await res.json()) as { version?: unknown };
        const version = typeof data.version === "string" ? data.version.trim() : "";
        if (!stopped && version && newerVersion(version, current) && readDismissed() !== version) setLatest(version);
      } catch {
        /* offline or no manifest: try again later */
      }
    };
    void check();
    const t = setInterval(() => void check(), CHECK_EVERY_MS);
    return () => {
      stopped = true;
      clearInterval(t);
    };
  }, []);

  if (!latest) return null;
  return (
    <div
      role="status"
      className="flex shrink-0 items-center gap-3 border-b border-brand-200 bg-brand-50 px-3 py-1.5 text-[13px] text-brand-900 sm:px-4"
    >
      <span className="min-w-0 flex-1 truncate">A new version of the desktop app ({latest}) is ready.</span>
      <button
        type="button"
        onClick={() => desktopAction("update")}
        className="shrink-0 rounded-md bg-brand-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-brand-700"
      >
        Update now
      </button>
      <button
        type="button"
        onClick={() => {
          try {
            localStorage.setItem(DISMISSED_KEY, latest);
          } catch {
            /* storage unavailable: hide for now */
          }
          setLatest(null);
        }}
        aria-label="Dismiss"
        title="Dismiss"
        className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-brand-700 hover:bg-brand-100"
      >
        <IconX className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}
