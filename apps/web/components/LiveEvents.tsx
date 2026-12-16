"use client";

import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { liveEventsUrl, recoverProxySignIn, type LiveEvent } from "@cos/api-client";

type Listener = (event: LiveEvent) => void;
type LiveContext = { connected: boolean; subscribe: (listener: Listener) => () => void };

const Ctx = createContext<LiveContext | null>(null);

const MAX_BACKOFF_MS = 30_000;
const FALLBACK_POLL_MS = 15_000;

/** One WebSocket per signed-in tab, shared by every page; reconnects with jittered backoff. */
export function LiveEventsProvider({ children }: { children: React.ReactNode }) {
  const listeners = useRef(new Set<Listener>());
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let stopped = false;
    let attempt = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const schedule = () => {
      if (stopped) return;
      const delay = Math.min(MAX_BACKOFF_MS, 1000 * 2 ** attempt) + Math.random() * 500;
      attempt += 1;
      timer = setTimeout(connect, delay);
    };

    function connect() {
      if (stopped) return;
      try {
        ws = new WebSocket(liveEventsUrl(window.location));
      } catch {
        schedule();
        return;
      }
      ws.onopen = () => {
        attempt = 0;
        setConnected(true);
      };
      ws.onmessage = (msg) => {
        try {
          const event = JSON.parse(String(msg.data)) as LiveEvent;
          if (event && typeof event.type === "string") listeners.current.forEach((l) => l(event));
        } catch {
          /* ignore malformed frames */
        }
      };
      ws.onclose = () => {
        setConnected(false);
        // Repeated failures to connect may mean the Entra proxy's sign-in expired.
        if (attempt >= 2) void recoverProxySignIn();
        schedule();
      };
      ws.onerror = () => ws?.close();
    }

    connect();
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
      ws?.close();
    };
  }, []);

  const subscribe = useCallback((listener: Listener) => {
    listeners.current.add(listener);
    return () => {
      listeners.current.delete(listener);
    };
  }, []);

  return <Ctx.Provider value={{ connected, subscribe }}>{children}</Ctx.Provider>;
}

function useLive(): LiveContext {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useLiveEvents must be used inside <LiveEventsProvider>");
  return ctx;
}

/** Call `handler` for every live event (the latest handler is always used). */
export function useLiveEvents(handler: Listener): { connected: boolean } {
  const { connected, subscribe } = useLive();
  const latest = useRef(handler);
  useEffect(() => {
    latest.current = handler;
  }, [handler]);
  useEffect(() => subscribe((e) => latest.current(e)), [subscribe]);
  return { connected };
}

/**
 * Re-run `refresh` when a matching live event arrives, and every 15 s while the socket is down
 * so pages stay current even without WebSockets.
 */
export function useLiveRefresh(refresh: () => void, match: (e: LiveEvent) => boolean): { connected: boolean } {
  const { connected } = useLiveEvents((e) => {
    if (match(e)) refresh();
  });
  useEffect(() => {
    if (connected) return;
    const t = setInterval(refresh, FALLBACK_POLL_MS);
    return () => clearInterval(t);
  }, [connected, refresh]);
  return { connected };
}
