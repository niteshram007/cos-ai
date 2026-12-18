"use client";

import { useState } from "react";

export type NotifyPermission = NotificationPermission | "unsupported";

function current(): NotifyPermission {
  return typeof window === "undefined" || !("Notification" in window) ? "unsupported" : Notification.permission;
}

/**
 * Browser notification permission for "meeting starting" alerts, and a function that asks for
 * it. Only call `request` from a click: browsers ignore (or penalise) asking on page load.
 */
export function useNotifyPermission(): [NotifyPermission, () => void] {
  const [permission, setPermission] = useState<NotifyPermission>(current);
  const request = () => {
    if (current() === "unsupported") return;
    void Notification.requestPermission()
      .then(setPermission)
      .catch(() => setPermission(current()));
  };
  return [permission, request];
}
