"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import type { Me, Notification } from "@cos/api-client";
import { ContextPanel } from "@/components/ContextPanel";
import { DesktopUpdateBanner } from "@/components/DesktopUpdateBanner";
import { Menu } from "@/components/Menu";
import { MICROSOFT, NAV, Sidebar } from "@/components/Sidebar";
import { CallWatcher } from "@/components/recorder/CallWatcher";
import { MeetingStartPrompt } from "@/components/recorder/MeetingPrompt";
import { RecorderBar, RecorderProvider } from "@/components/recorder/RecorderProvider";
import { TaskBar } from "@/components/TaskBar";
import { Toasts } from "@/components/Toasts";
import { useWorkspace, WorkspaceProvider } from "@/components/Workspace";
import { IconBell, IconChevronDown, IconEdit, IconMenu, IconPanelRight, IconSidebar, IconTrash } from "@/components/icons";

const SIDEBAR_KEY = "cos.sidebar";
const PANEL_KEY = "cos.panel";

function readPref(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
function writePref(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* storage unavailable */
  }
}

const iconBtn =
  "flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-slate-500 transition hover:bg-black/[0.05] hover:text-slate-800";

function Bell({ notifications, onOpen, onMarkAll }: { notifications: Notification[]; onOpen: () => void; onMarkAll: () => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const unread = notifications.filter((n) => !n.read).length;

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const esc = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        button.current?.focus();
      }
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", esc);
    };
  }, [open]);

  return (
    <div ref={ref} className="relative">
      <button
        ref={button}
        onClick={() => {
          setOpen((o) => !o);
          if (!open) onOpen();
        }}
        aria-label={`Notifications${unread ? ` (${unread} unread)` : ""}`}
        aria-expanded={open}
        className={`${iconBtn} relative`}
      >
        <IconBell className="h-[18px] w-[18px]" />
        {unread > 0 && (
          <span className="absolute top-1 right-1 flex h-3.5 min-w-3.5 items-center justify-center rounded-full bg-brand-600 px-0.5 text-[9px] font-semibold text-white ring-2 ring-canvas">
            {unread > 9 ? "9+" : unread}
          </span>
        )}
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-1.5 w-80 max-w-[calc(100vw-1.5rem)] animate-fade-in overflow-hidden rounded-md border border-line bg-white shadow-sm">
          <div className="flex items-center justify-between border-b border-line px-4 py-2.5">
            <span className="text-sm font-medium text-slate-900">Notifications</span>
            {unread > 0 && (
              <button onClick={onMarkAll} className="text-xs text-brand-700 hover:text-brand-900">
                Mark all read
              </button>
            )}
          </div>
          <ul className="max-h-96 divide-y divide-line overflow-y-auto">
            {notifications.length === 0 && <li className="px-4 py-5 text-sm text-slate-500">Nothing yet.</li>}
            {notifications.map((n) => {
              const inner = (
                <div className="flex items-start gap-2.5">
                  {!n.read && <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-brand-500" aria-label="Unread" />}
                  <div className="min-w-0">
                    <div className="truncate text-sm font-medium text-slate-800">{n.title}</div>
                    {n.body && <div className="line-clamp-2 text-xs text-slate-500">{n.body}</div>}
                    <div className="mt-0.5 text-[11px] text-slate-400">{new Date(n.created_at).toLocaleString()}</div>
                  </div>
                </div>
              );
              const internal = n.link?.startsWith("/");
              return (
                <li key={n.id} className="px-4 py-2.5 transition hover:bg-slate-50">
                  {n.link ? (
                    internal ? (
                      <Link href={n.link} onClick={() => setOpen(false)} className="block">
                        {inner}
                      </Link>
                    ) : (
                      <a href={n.link} target="_blank" rel="noreferrer" className="block">
                        {inner}
                      </a>
                    )
                  ) : (
                    inner
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}

function pageLabel(pathname: string): string {
  if (pathname === "/app/chat") return "Chat";
  if (pathname === "/app") return "Today";
  if (pathname.startsWith("/app/tasks/")) return "Task";
  const all = [...NAV, ...MICROSOFT];
  return all.find((n) => pathname === n.href || pathname.startsWith(`${n.href}/`))?.label ?? "Chief of Staff";
}

/** The conversation title with its ⌄ menu (rename inline, delete). */
function ChatTitle() {
  const ws = useWorkspace();
  const conv = ws.conversations?.find((c) => c.id === ws.selection.id) ?? null;
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState("");
  const done = useRef(false);

  if (!ws.selection.id) return <h1 className="truncate text-[14px] font-medium text-slate-800">New chat</h1>;
  if (editing)
    return (
      <form
        className="min-w-0 flex-1"
        onSubmit={(e) => {
          e.preventDefault();
          done.current = true;
          setEditing(false);
          if (conv) ws.renameConversation(conv.id, title);
        }}
      >
        <input
          autoFocus
          value={title}
          maxLength={200}
          onChange={(e) => setTitle(e.target.value)}
          onFocus={(e) => e.currentTarget.select()}
          onBlur={() => {
            if (!done.current && conv && title.trim() && title.trim() !== conv.title) ws.renameConversation(conv.id, title);
            setEditing(false);
          }}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              done.current = true;
              setEditing(false);
            }
          }}
          aria-label="Conversation name"
          className="w-full max-w-md rounded-lg border border-brand-300 bg-white px-2 py-1 text-[14px] text-slate-900 shadow-sm focus:outline-none"
        />
      </form>
    );
  return (
    <Menu
      label="Conversation options"
      className="relative min-w-0"
      triggerClassName="flex max-w-full min-w-0 items-center gap-1 rounded-lg px-2 py-1 text-[14px] font-medium text-slate-800 transition hover:bg-black/[0.045]"
      trigger={
        <>
          <span className="truncate">{conv?.title ?? "New chat"}</span>
          <IconChevronDown className="h-4 w-4 shrink-0 text-slate-500" />
        </>
      }
      items={[
        {
          label: "Rename",
          icon: <IconEdit className="h-4 w-4" />,
          disabled: !conv,
          onSelect: () => {
            done.current = false;
            setTitle(conv?.title ?? "");
            setEditing(true);
          },
        },
        { label: "Delete", icon: <IconTrash className="h-4 w-4" />, danger: true, disabled: !conv, onSelect: () => conv && ws.deleteConversation(conv.id) },
      ]}
    />
  );
}

function Shell({ me, onLogout, children }: { me: Me; onLogout: () => void; children: React.ReactNode }) {
  const pathname = usePathname();
  const ws = useWorkspace();
  const chat = pathname === "/app/chat";
  const [collapsed, setCollapsed] = useState(false);
  const [drawer, setDrawer] = useState(false);
  const [panel, setPanel] = useState(false);
  const [wide, setWide] = useState(true);

  useEffect(() => {
    // Layout preferences are per viewer and live in the browser; read after hydration.
    const xl = window.matchMedia("(min-width: 1280px)");
    const p = readPref(PANEL_KEY);
    /* eslint-disable react-hooks/set-state-in-effect */
    setCollapsed(readPref(SIDEBAR_KEY) === "collapsed");
    // Closed unless the person opened it before: the page itself is the focus.
    setPanel(p === "open" && xl.matches);
    setWide(xl.matches);
    /* eslint-enable react-hooks/set-state-in-effect */
    const onChange = () => {
      setWide(xl.matches);
      if (!xl.matches) setPanel(false);
    };
    xl.addEventListener("change", onChange);
    return () => xl.removeEventListener("change", onChange);
  }, []);

  // Name the tab after the page. Next.js re-applies the default metadata title after client
  // navigations, so keep ours in place when the head changes.
  useEffect(() => {
    const want = `${pageLabel(pathname)} · Chief of Staff`;
    const apply = () => {
      if (document.title !== want) document.title = want;
    };
    apply();
    const obs = new MutationObserver(apply);
    obs.observe(document.head, { subtree: true, childList: true, characterData: true });
    return () => obs.disconnect();
  }, [pathname]);

  // Esc closes the overlays on narrow screens.
  useEffect(() => {
    if (!drawer && !(panel && !wide)) return;
    const esc = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setDrawer(false);
      if (!wide) setPanel(false);
    };
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, [drawer, panel, wide]);

  const toggleCollapsed = () => {
    const next = !collapsed;
    setCollapsed(next);
    writePref(SIDEBAR_KEY, next ? "collapsed" : "open");
    // Keep keyboard focus on the matching toggle once the layout has changed.
    requestAnimationFrame(() =>
      document.querySelector<HTMLButtonElement>(next ? "#expand-sidebar" : '[aria-label="Collapse sidebar"]')?.focus(),
    );
  };
  const togglePanel = () => {
    setPanel((p) => {
      if (wide) writePref(PANEL_KEY, p ? "closed" : "open");
      return !p;
    });
  };

  return (
    <div className="flex h-dvh flex-col overflow-hidden bg-canvas">
      <DesktopUpdateBanner />
      <RecorderBar />
      <MeetingStartPrompt />
      <CallWatcher />
      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* Sidebar: inline on desktop (collapsible), a drawer on narrow screens. */}
        <aside
          aria-label="Sidebar"
          className={`hidden shrink-0 overflow-hidden border-line bg-[#f4f3f0] transition-[width] duration-200 ease-out md:block ${
            collapsed ? "w-0 border-r-0" : "w-[272px] border-r"
          }`}
        >
          <div className="h-full w-[272px]" inert={collapsed}>
            <Sidebar me={me} onLogout={onLogout} onClose={toggleCollapsed} mobile={false} />
          </div>
        </aside>
        {drawer && (
          <div className="fixed inset-0 z-40 md:hidden" role="dialog" aria-modal="true" aria-label="Menu">
            <div className="absolute inset-0 animate-fade-in bg-black/25" onClick={() => setDrawer(false)} />
            <div className="absolute inset-y-0 left-0 w-[86%] max-w-[300px] animate-slide-in-left border-r border-line bg-[#f4f3f0] shadow-xl">
              <Sidebar me={me} onLogout={onLogout} onClose={() => setDrawer(false)} mobile />
            </div>
          </div>
        )}

        <div className="flex min-w-0 flex-1 flex-col">
          <header className="flex h-12 shrink-0 items-center gap-1.5 px-2 sm:px-3">
            <button onClick={() => setDrawer(true)} aria-label="Open menu" className={`${iconBtn} md:hidden`}>
              <IconMenu className="h-[18px] w-[18px]" />
            </button>
            {collapsed && (
              <button id="expand-sidebar" onClick={toggleCollapsed} aria-label="Expand sidebar" title="Expand sidebar" className={`${iconBtn} hidden md:flex`}>
                <IconSidebar className="h-[18px] w-[18px]" />
              </button>
            )}
            <div className="flex min-w-0 flex-1 items-center">
              {chat ? <ChatTitle /> : <span className="truncate px-2 text-[14px] text-slate-500">{pageLabel(pathname)}</span>}
            </div>
            <Bell notifications={ws.notifications} onOpen={ws.reloadNotifications} onMarkAll={ws.markAllNotificationsRead} />
            <button
              onClick={togglePanel}
              aria-label={panel ? "Hide context panel" : "Show context panel"}
              aria-pressed={panel}
              title={panel ? "Hide context" : "Show context"}
              className={`${iconBtn} ${panel ? "bg-black/[0.06] text-slate-800" : ""}`}
            >
              <IconPanelRight className="h-[18px] w-[18px]" />
            </button>
          </header>

          <div className="flex min-h-0 flex-1">
            <div className="flex min-w-0 flex-1 flex-col">
              <TaskBar />
              <main id="main" className={`min-h-0 min-w-0 flex-1 ${chat ? "flex flex-col" : "overflow-y-auto"}`}>
                {chat ? children : <div className="mx-auto w-full max-w-6xl px-4 pt-4 pb-10 sm:px-6 md:px-8">{children}</div>}
              </main>
            </div>
            {panel && wide && (
              <aside aria-label="Context" className="w-[300px] shrink-0 animate-fade-in border-l border-line bg-[#fcfbfa]">
                <ContextPanel onClose={togglePanel} />
              </aside>
            )}
          </div>
        </div>
      </div>

      <Toasts />
      {panel && !wide && (
        <div className="fixed inset-0 z-40" role="dialog" aria-modal="true" aria-label="Context">
          <div className="absolute inset-0 animate-fade-in bg-black/25" onClick={() => setPanel(false)} />
          <div className="absolute inset-y-0 right-0 w-[88%] max-w-[320px] animate-slide-in-right border-l border-line bg-[#fcfbfa] shadow-xl">
            <ContextPanel onClose={() => setPanel(false)} />
          </div>
        </div>
      )}
    </div>
  );
}

export function AppShell({ me, onLogout, children }: { me: Me; onLogout: () => void; children: React.ReactNode }) {
  return (
    <WorkspaceProvider>
      {/* The browser meeting recorder lives here so a recording survives in-app navigation. */}
      <RecorderProvider>
        <Shell me={me} onLogout={onLogout}>
          {children}
        </Shell>
      </RecorderProvider>
    </WorkspaceProvider>
  );
}
