"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { api, ApiError } from "@cos/api-client";
import { btn, btnPrimary } from "@cos/ui";
import { Dialog } from "@/components/Dialog";

const WARNING_SECONDS = 60;
const ACTIVITY_EVENTS = ["pointerdown", "pointermove", "keydown", "touchstart", "wheel"] as const;
/** Shared between tabs so working in one tab keeps the others signed in too. */
const SHARED_KEY = "cos.lastActivity";

function readShared(): number {
  try {
    return Number(localStorage.getItem(SHARED_KEY)) || 0;
  } catch {
    return 0;
  }
}

/**
 * Web sessions only: after `minutes` without input (pointer, keys, touch, wheel, or coming back to
 * the tab; background polling doesn't count), warn for 60 seconds, then sign out.
 */
export function IdleSignOut({ minutes }: { minutes: number }) {
  const router = useRouter();
  const last = useRef(0);
  const sharedAt = useRef(0);
  const warnedAt = useRef<number | null>(null);
  const [secondsLeft, setSecondsLeft] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const idleMs = minutes * 60_000;

  const markActive = useCallback(() => {
    if (warnedAt.current !== null) return; // once warned, only "Stay signed in" keeps the session
    const now = Date.now();
    last.current = now;
    if (now - sharedAt.current > 5_000) {
      sharedAt.current = now;
      try {
        localStorage.setItem(SHARED_KEY, String(now));
      } catch {
        /* storage unavailable */
      }
    }
  }, []);

  const signOut = useCallback(async () => {
    warnedAt.current = null;
    setSecondsLeft(null);
    await api.logout().catch(() => undefined);
    router.replace("/login?error=idle");
  }, [router]);

  // Watch for activity and for the idle limit.
  useEffect(() => {
    if (idleMs <= 0) return;
    last.current = Date.now();
    const check = () => {
      const now = Date.now();
      if (warnedAt.current !== null) {
        // Someone is active in another tab: drop the warning here.
        if (readShared() > warnedAt.current) {
          warnedAt.current = null;
          last.current = now;
          setSecondsLeft(null);
          return;
        }
        const left = Math.ceil((warnedAt.current + WARNING_SECONDS * 1000 - now) / 1000);
        if (left <= 0) void signOut();
        else setSecondsLeft(left);
        return;
      }
      const idle = now - Math.max(last.current, readShared());
      if (idle >= idleMs + WARNING_SECONDS * 1000) {
        // The warning time already passed unseen (e.g. the computer was asleep).
        void signOut();
      } else if (idle >= idleMs) {
        warnedAt.current = now;
        setSecondsLeft(WARNING_SECONDS);
      }
    };
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      check();
      markActive();
    };
    for (const name of ACTIVITY_EVENTS) window.addEventListener(name, markActive, { passive: true, capture: true });
    document.addEventListener("visibilitychange", onVisible);
    const timer = setInterval(check, 1_000);
    return () => {
      for (const name of ACTIVITY_EVENTS) window.removeEventListener(name, markActive, { capture: true });
      document.removeEventListener("visibilitychange", onVisible);
      clearInterval(timer);
    };
  }, [idleMs, markActive, signOut]);

  const stay = async () => {
    setBusy(true);
    try {
      await api.me(); // any signed-in request counts as activity on the server
      warnedAt.current = null;
      setSecondsLeft(null);
      markActive();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) router.replace("/login?error=idle");
    } finally {
      setBusy(false);
    }
  };

  if (secondsLeft === null) return null;
  return (
    <Dialog
      title="You'll be signed out"
      role="alertdialog"
      layer="top"
      description="You haven't used Chief of Staff for a while. To keep your account safe, you'll be signed out soon."
    >
      <p className="text-sm text-slate-700">
        Signing out in <span className="font-semibold tabular-nums">{secondsLeft}</span> second{secondsLeft === 1 ? "" : "s"}.
      </p>
      <div className="mt-4 flex flex-wrap gap-2">
        <button type="button" onClick={stay} disabled={busy} className={btnPrimary} data-autofocus>
          Stay signed in
        </button>
        <button type="button" onClick={() => void signOut()} className={btn}>
          Sign out now
        </button>
      </div>
    </Dialog>
  );
}
