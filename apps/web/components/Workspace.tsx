"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import {
  api,
  type Approval,
  type Briefing,
  type ConversationSummary,
  type Notification,
  type Report,
  type Usage,
} from "@cos/api-client";
import { useLiveEvents, useLiveRefresh } from "@/components/LiveEvents";

/** A request to show a conversation (or a new chat when id is null) on the Command page. */
export type Selection = { id: string | null; nonce: number };

type WorkspaceValue = {
  conversations: ConversationSummary[] | null;
  reloadConversations: () => void;
  selection: Selection;
  /** Show this conversation (null = new chat) on the Command page, navigating there if needed. */
  selectConversation: (id: string | null) => void;
  /** The Command page started a new conversation: record it without reloading it. */
  adoptConversation: (id: string | null) => void;
  renameConversation: (id: string, title: string) => Promise<void>;
  /** Asks for confirmation, deletes, and leaves the chat if it was open. */
  deleteConversation: (id: string) => Promise<void>;
  chatBusy: boolean;
  setChatBusy: (busy: boolean) => void;

  briefing: Briefing | null;
  reloadBriefing: () => void;
  usage: { today: Usage; month: Usage } | null;
  reloadUsage: () => void;
  latestReport: Report | null;
  reportsVersion: number;
  approvals: Approval[];
  reloadApprovals: () => void;
  notifications: Notification[];
  reloadNotifications: () => void;
  markAllNotificationsRead: () => Promise<void>;
  connected: boolean;
};

const Ctx = createContext<WorkspaceValue | null>(null);

export function useWorkspace(): WorkspaceValue {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useWorkspace must be used inside <WorkspaceProvider>");
  return ctx;
}

const POLL_MS = 60_000;

function initialConversation(): string | null {
  if (typeof window === "undefined" || window.location.pathname !== "/app") return null;
  return new URLSearchParams(window.location.search).get("c");
}

/** Shared state for the shell, the sidebar, the context panel and the Command page. */
export function WorkspaceProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const [conversations, setConversations] = useState<ConversationSummary[] | null>(null);
  const [selection, setSelection] = useState<Selection>(() => ({ id: initialConversation(), nonce: 0 }));
  const [chatBusy, setChatBusy] = useState(false);
  const [briefing, setBriefing] = useState<Briefing | null>(null);
  const [usage, setUsage] = useState<{ today: Usage; month: Usage } | null>(null);
  const [latestReport, setLatestReport] = useState<Report | null>(null);
  const [reportsVersion, setReportsVersion] = useState(0);
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [notifications, setNotifications] = useState<Notification[]>([]);

  const reloadConversations = useCallback(() => {
    api.conversations().then((r) => setConversations(r.conversations)).catch(() => undefined);
  }, []);
  const reloadBriefing = useCallback(() => {
    api.briefing().then(setBriefing).catch(() => undefined);
  }, []);
  const reloadUsage = useCallback(() => {
    api.usage().then(setUsage).catch(() => undefined);
  }, []);
  const reloadReports = useCallback(() => {
    api.reports(1).then((r) => setLatestReport(r.reports[0] ?? null)).catch(() => undefined);
  }, []);
  const reloadApprovals = useCallback(() => {
    api.approvals("pending").then((r) => setApprovals(r.approvals)).catch(() => undefined);
  }, []);
  const reloadNotifications = useCallback(() => {
    api.notifications(false).then((r) => setNotifications(r.notifications)).catch(() => undefined);
  }, []);

  useEffect(() => {
    reloadConversations();
    reloadBriefing();
    reloadUsage();
    reloadReports();
  }, [reloadConversations, reloadBriefing, reloadUsage, reloadReports]);

  const poll = useCallback(() => {
    reloadNotifications();
    reloadApprovals();
  }, [reloadNotifications, reloadApprovals]);
  useEffect(() => {
    poll();
    const t = setInterval(poll, POLL_MS);
    return () => clearInterval(t);
  }, [poll, pathname]);

  const { connected } = useLiveRefresh(poll, (e) => ["approval.created", "task.updated", "conversation.notice"].includes(e.type));

  const briefingTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useLiveEvents((e) => {
    // Microsoft 365 was just connected (sign-in finished in a browser): pick up the new state.
    if (e.type === "microsoft.connected") window.location.reload();
    if (e.type === "notification") {
      // Count it straight away; the next poll reconciles with the server.
      const n = e.data;
      setNotifications((all) => (all.some((x) => x.id === n.id) ? all : [{ ...n, read: false }, ...all]));
    }
    if (e.type === "conversation.notice" || e.type === "conversation.updated") reloadConversations();
    if (e.type === "report.created") {
      reloadReports();
      setReportsVersion((v) => v + 1);
    }
    if (["task.updated", "conversation.notice", "approval.created", "device.status"].includes(e.type)) {
      if (briefingTimer.current) clearTimeout(briefingTimer.current);
      briefingTimer.current = setTimeout(reloadBriefing, 600);
    }
  });

  const selectConversation = useCallback(
    (id: string | null) => {
      if (chatBusy) return;
      setSelection((s) => ({ id, nonce: s.nonce + 1 }));
      if (pathname !== "/app") router.push(id ? `/app?c=${encodeURIComponent(id)}` : "/app");
    },
    [chatBusy, pathname, router],
  );

  const adoptConversation = useCallback((id: string | null) => {
    setSelection((s) => (s.id === id ? s : { id, nonce: s.nonce }));
  }, []);

  const renameConversation = useCallback(
    async (id: string, title: string) => {
      const t = title.trim();
      if (!t) return;
      setConversations((all) => all?.map((c) => (c.id === id ? { ...c, title: t } : c)) ?? all);
      await api.renameConversation(id, t).catch(() => undefined);
      reloadConversations();
    },
    [reloadConversations],
  );

  const deleteConversation = useCallback(
    async (id: string) => {
      const c = conversations?.find((x) => x.id === id);
      if (!window.confirm(`Delete “${c?.title ?? "this conversation"}”? This can't be undone. Tasks and documents it created are kept.`)) return;
      await api.deleteConversation(id).catch(() => undefined);
      setConversations((all) => all?.filter((x) => x.id !== id) ?? all);
      if (selection.id === id) setSelection((s) => ({ id: null, nonce: s.nonce + 1 }));
      reloadConversations();
    },
    [conversations, reloadConversations, selection.id],
  );

  const markAllNotificationsRead = useCallback(async () => {
    await api.markNotificationsRead().catch(() => undefined);
    reloadNotifications();
  }, [reloadNotifications]);

  const value = useMemo<WorkspaceValue>(
    () => ({
      conversations,
      reloadConversations,
      selection,
      selectConversation,
      adoptConversation,
      renameConversation,
      deleteConversation,
      chatBusy,
      setChatBusy,
      briefing,
      reloadBriefing,
      usage,
      reloadUsage,
      latestReport,
      reportsVersion,
      approvals,
      reloadApprovals,
      notifications,
      reloadNotifications,
      markAllNotificationsRead,
      connected,
    }),
    [
      conversations,
      reloadConversations,
      selection,
      selectConversation,
      adoptConversation,
      renameConversation,
      deleteConversation,
      chatBusy,
      briefing,
      reloadBriefing,
      usage,
      reloadUsage,
      latestReport,
      reportsVersion,
      approvals,
      reloadApprovals,
      notifications,
      reloadNotifications,
      markAllNotificationsRead,
      connected,
    ],
  );

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
