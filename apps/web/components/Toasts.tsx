"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import type { NotificationEvent } from "@cos/api-client";
import { useLiveEvents } from "@/components/LiveEvents";
import { IconBell, IconReport, IconShield, IconX } from "@/components/icons";

const VISIBLE = 3;
const DISMISS_MS = 6000;

function KindIcon({ kind }: { kind: string }) {
  if (kind === "task_completed")
    return (
      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-emerald-50 text-emerald-600">
        <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="m5 12.5 4.5 4.5L19 7.5" />
        </svg>
      </span>
    );
  if (kind === "task_failed")
    return (
      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-rose-50 text-rose-600">
        <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" aria-hidden="true">
          <path d="M7 7l10 10M17 7 7 17" />
        </svg>
      </span>
    );
  if (kind === "approval")
    return (
      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-amber-50 text-amber-600">
        <IconShield className="h-4 w-4" />
      </span>
    );
  if (kind === "report")
    return (
      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-brand-50 text-brand-700">
        <IconReport className="h-4 w-4" />
      </span>
    );
  return (
    <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-slate-100 text-slate-600">
      <IconBell className="h-4 w-4" />
    </span>
  );
}

function Toast({ n, onClose, onOpen }: { n: NotificationEvent; onClose: (id: string) => void; onOpen: (n: NotificationEvent) => void }) {
  const [paused, setPaused] = useState(false);
  const remaining = useRef(DISMISS_MS);
  const started = useRef(0);

  // Auto-dismiss, pausing while hovered or focused.
  useEffect(() => {
    if (paused) return;
    started.current = Date.now();
    const t = setTimeout(() => onClose(n.id), remaining.current);
    return () => {
      clearTimeout(t);
      remaining.current = Math.max(800, remaining.current - (Date.now() - started.current));
    };
  }, [paused, onClose, n.id]);

  const body = (
    <>
      <KindIcon kind={n.kind} />
      <span className="min-w-0 flex-1">
        <span className="block text-[14px] leading-snug font-medium text-slate-900">{n.title}</span>
        {n.body && <span className="mt-0.5 line-clamp-2 block text-[13px] leading-snug text-slate-500">{n.body}</span>}
      </span>
    </>
  );

  return (
    <li
      className="pointer-events-auto relative w-full animate-fade-up overflow-hidden rounded-xl border border-line bg-white shadow-[0_12px_32px_-10px_rgb(0_0_0/0.22),0_2px_6px_rgb(0_0_0/0.05)]"
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={() => setPaused(false)}
    >
      {n.link ? (
        <button onClick={() => onOpen(n)} className="flex w-full items-start gap-3 py-3 pr-10 pl-3 text-left transition hover:bg-slate-50">
          {body}
        </button>
      ) : (
        <div className="flex items-start gap-3 py-3 pr-10 pl-3">{body}</div>
      )}
      <button
        onClick={() => onClose(n.id)}
        aria-label="Dismiss notification"
        className="absolute top-2 right-2 flex h-7 w-7 items-center justify-center rounded-md text-slate-400 transition hover:bg-black/[0.05] hover:text-slate-700"
      >
        <IconX className="h-3.5 w-3.5" />
      </button>
      {/* Time left before it closes by itself. */}
      <span
        aria-hidden="true"
        className="absolute bottom-0 left-0 h-0.5 bg-brand-500/40"
        style={{ animation: `toast-timer ${DISMISS_MS}ms linear forwards`, animationPlayState: paused ? "paused" : "running" }}
      />
    </li>
  );
}

/** Live notifications as a small toast stack: bottom-right on desktop, top on phones. */
export function Toasts() {
  const router = useRouter();
  const [items, setItems] = useState<NotificationEvent[]>([]);

  useLiveEvents((e) => {
    if (e.type !== "notification") return;
    const n = e.data;
    setItems((all) => (all.some((x) => x.id === n.id) ? all : [...all, n]));
  });

  const close = useCallback((id: string) => setItems((all) => all.filter((x) => x.id !== id)), []);
  const open = useCallback(
    (n: NotificationEvent) => {
      close(n.id);
      if (!n.link) return;
      if (n.link.startsWith("/")) router.push(n.link);
      else window.open(n.link, "_blank", "noopener,noreferrer");
    },
    [close, router],
  );

  // The oldest stay queued until there is room.
  const visible = items.slice(0, VISIBLE);
  return (
    <div
      role="status"
      aria-live="polite"
      aria-label="Notifications"
      className="pointer-events-none fixed inset-x-3 top-3 z-[60] sm:inset-x-auto sm:top-auto sm:right-5 sm:bottom-5 sm:w-[360px]"
    >
      <ul className="flex flex-col gap-2">
        {visible.map((n) => (
          <Toast key={n.id} n={n} onClose={close} onOpen={open} />
        ))}
      </ul>
      {items.length > VISIBLE && (
        <p className="pointer-events-auto mt-2 text-center text-[12px] text-slate-500 sm:text-right">+{items.length - VISIBLE} more</p>
      )}
    </div>
  );
}
