"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";
import { inDesktopApp, type ConversationSummary, type Me } from "@cos/api-client";
import { Menu } from "@/components/Menu";
import { Orb } from "@/components/Orb";
import { useWorkspace } from "@/components/Workspace";
import {
  IconChevronDown,
  IconCommitments,
  IconDevices,
  IconDots,
  IconEdit,
  IconLaptop,
  IconLibrary,
  IconLogout,
  IconMeetings,
  IconMemory,
  IconMind,
  IconPlus,
  IconSearch,
  IconSettings,
  IconSidebar,
  IconToday,
  IconTrash,
  IconX,
} from "@/components/icons";

type NavItem = { href: string; label: string; icon: (p: { className?: string }) => React.ReactNode };

export const NAV: NavItem[] = [
  // Meetings works without Microsoft 365 too: desktop recordings and uploads land there.
  { href: "/app/meetings", label: "Meetings", icon: IconMeetings },
  { href: "/app/library", label: "Library", icon: IconLibrary },
  { href: "/app/mind", label: "Mind", icon: IconMind },
  { href: "/app/memory", label: "Memory", icon: IconMemory },
  { href: "/app/devices", label: "Devices", icon: IconDevices },
  { href: "/app/settings", label: "Settings", icon: IconSettings },
];
export const MICROSOFT: NavItem[] = [
  { href: "/app/today", label: "Today", icon: IconToday },
  { href: "/app/commitments", label: "Commitments", icon: IconCommitments },
];

const AGENT_OPEN_KEY = "cos.agentOpen";

const row =
  "group flex w-full items-center gap-2.5 rounded-lg px-2.5 py-[7px] text-left text-[14px] transition-colors duration-150 focus-visible:outline-offset-[-2px]";
const idle = "text-slate-700 hover:bg-black/[0.045]";
const activeRow = "bg-black/[0.065] text-slate-900 font-medium";

function NavLink({ item, active, badge, onNavigate }: { item: NavItem; active: boolean; badge?: number; onNavigate: () => void }) {
  const Icon = item.icon;
  return (
    <Link href={item.href} aria-current={active ? "page" : undefined} onClick={onNavigate} className={`${row} ${active ? activeRow : idle}`}>
      <Icon className={`h-[17px] w-[17px] shrink-0 ${active ? "text-slate-800" : "text-slate-500 group-hover:text-slate-700"}`} />
      <span className="truncate">{item.label}</span>
      {badge ? (
        <span className="ml-auto rounded-full bg-amber-100 px-1.5 text-[11px] font-semibold text-amber-800" aria-label={`${badge} pending`}>
          {badge}
        </span>
      ) : null}
    </Link>
  );
}

function ConversationRow({ c, active, disabled, onOpen }: { c: ConversationSummary; active: boolean; disabled: boolean; onOpen: () => void }) {
  const ws = useWorkspace();
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(c.title ?? "");
  const done = useRef(false);

  const start = () => {
    done.current = false;
    setTitle(c.title ?? "");
    setEditing(true);
  };
  const finish = (save: boolean) => {
    if (done.current) return;
    done.current = true;
    setEditing(false);
    if (save && title.trim() && title.trim() !== c.title) ws.renameConversation(c.id, title);
  };

  if (editing)
    return (
      <li>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            finish(true);
          }}
        >
          <input
            autoFocus
            value={title}
            maxLength={200}
            onChange={(e) => setTitle(e.target.value)}
            onBlur={() => finish(true)}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                e.stopPropagation();
                finish(false);
              }
            }}
            onFocus={(e) => e.currentTarget.select()}
            aria-label="Conversation name"
            className="w-full rounded-lg border border-brand-300 bg-white px-2.5 py-[6px] text-[14px] text-slate-900 shadow-sm focus:outline-none"
          />
        </form>
      </li>
    );

  return (
    <li className="group/row relative">
      <button
        onClick={onOpen}
        onDoubleClick={start}
        disabled={disabled && !active}
        aria-current={active ? "page" : undefined}
        title={disabled && !active ? "Wait for the reply to finish" : (c.title ?? "Untitled")}
        className={`${row} pr-9 ${active ? activeRow : idle} disabled:cursor-not-allowed`}
      >
        <span className="truncate">{c.title ?? "Untitled"}</span>
      </button>
      <Menu
        label={`Options for ${c.title ?? "conversation"}`}
        align="right"
        className="absolute top-1/2 right-1 -translate-y-1/2 opacity-0 transition-opacity group-hover/row:opacity-100 focus-within:opacity-100 has-[[aria-expanded=true]]:z-30 has-[[aria-expanded=true]]:opacity-100 [@media(hover:none)]:opacity-100"
        triggerClassName="flex h-6 w-6 items-center justify-center rounded-md text-slate-500 hover:bg-black/[0.07] hover:text-slate-800"
        trigger={<IconDots className="h-4 w-4" />}
        items={[
          { label: "Rename", icon: <IconEdit className="h-4 w-4" />, onSelect: start },
          { label: "Delete", icon: <IconTrash className="h-4 w-4" />, danger: true, onSelect: () => ws.deleteConversation(c.id) },
        ]}
      />
    </li>
  );
}

export function Sidebar({
  me,
  onLogout,
  onClose,
  mobile,
}: {
  me: Me;
  onLogout: () => void;
  /** Collapse (desktop) or close the drawer (mobile). */
  onClose: () => void;
  mobile: boolean;
}) {
  const pathname = usePathname();
  const router = useRouter();
  const ws = useWorkspace();
  const [searching, setSearching] = useState(false);
  const [query, setQuery] = useState("");
  const [agentOpen, setAgentOpen] = useState(true);
  const searchInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    try {
      // Per-viewer preference; read after hydration.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      if (localStorage.getItem(AGENT_OPEN_KEY) === "0") setAgentOpen(false);
    } catch {
      /* storage unavailable */
    }
  }, []);
  const toggleAgent = () => {
    const next = !agentOpen;
    setAgentOpen(next);
    try {
      localStorage.setItem(AGENT_OPEN_KEY, next ? "1" : "0");
    } catch {
      /* storage unavailable */
    }
  };

  useEffect(() => {
    if (searching) searchInput.current?.focus();
  }, [searching]);

  const navigate = () => {
    if (mobile) onClose();
  };
  const isActive = (href: string) => pathname === href || pathname.startsWith(`${href}/`);
  const onChat = pathname === "/app";
  const name = me.display_name ?? me.email;
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = [...(ws.conversations ?? [])].sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at));
    return q ? list.filter((c) => (c.title ?? "untitled").toLowerCase().includes(q)) : list;
  }, [ws.conversations, query]);
  // Administration is in the browser's admin console (user menu → Administration).
  const nav = NAV;

  const closeSearch = () => {
    setSearching(false);
    setQuery("");
  };

  return (
    <div className="flex h-full w-full flex-col">
      {/* Brand + collapse */}
      <div className="flex h-12 shrink-0 items-center gap-2 px-3">
        <button
          onClick={onClose}
          aria-label={mobile ? "Close menu" : "Collapse sidebar"}
          title={mobile ? "Close menu" : "Collapse sidebar"}
          className="flex h-8 w-8 items-center justify-center rounded-lg text-slate-500 transition hover:bg-black/[0.05] hover:text-slate-800"
        >
          {mobile ? <IconX className="h-[18px] w-[18px]" /> : <IconSidebar className="h-[18px] w-[18px]" />}
        </button>
        <Link href="/app" onClick={() => { ws.selectConversation(null); navigate(); }} className="flex min-w-0 items-center gap-2 rounded-lg px-1 py-1">
          <Orb size={18} />
          <span className="text-[14px] font-semibold tracking-tight text-slate-900">Chief of Staff</span>
        </Link>
        <span
          className={`ml-auto h-1.5 w-1.5 shrink-0 rounded-full ${ws.connected ? "bg-emerald-500" : "bg-slate-300"}`}
          title={ws.connected ? "Live updates connected" : "Reconnecting…"}
          aria-label={ws.connected ? "Live updates connected" : "Reconnecting"}
          role="status"
        />
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-3">
        <div className="space-y-px pt-1">
          <button
            onClick={() => {
              ws.selectConversation(null);
              navigate();
            }}
            disabled={ws.chatBusy}
            className={`${row} ${idle} disabled:opacity-50`}
          >
            <IconPlus className="h-[17px] w-[17px] shrink-0 text-slate-500 group-hover:text-slate-700" />
            New chat
          </button>
          {searching ? (
            <div className="relative px-0.5 py-0.5">
              <IconSearch className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-slate-400" />
              <input
                ref={searchInput}
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    e.stopPropagation();
                    closeSearch();
                  }
                }}
                onBlur={() => !query && setSearching(false)}
                placeholder="Search chats"
                aria-label="Search chats"
                className="w-full rounded-lg border border-line-strong bg-white py-[6px] pr-2 pl-8 text-[14px] text-slate-800 placeholder:text-slate-400 focus:border-brand-300 focus:outline-none focus:ring-3 focus:ring-brand-500/12"
              />
            </div>
          ) : (
            <button
              onClick={() => {
                setSearching(true);
                setAgentOpen(true);
              }}
              className={`${row} ${idle}`}
            >
              <IconSearch className="h-[17px] w-[17px] shrink-0 text-slate-500 group-hover:text-slate-700" />
              Search
            </button>
          )}
          <nav aria-label="Main" className="space-y-px">
            {nav.map((item) => (
              <NavLink key={item.href} item={item} active={isActive(item.href)} onNavigate={navigate} />
            ))}
          </nav>
        </div>

        {me.microsoft_connected && (
          <div className="mt-5">
            <div className="px-2.5 pb-1 text-[12px] font-medium text-slate-500">Microsoft 365</div>
            <nav aria-label="Microsoft 365" className="space-y-px">
              {MICROSOFT.map((item) => (
                <NavLink key={item.href} item={item} active={isActive(item.href)} onNavigate={navigate} />
              ))}
            </nav>
          </div>
        )}

        {/* Conversations live under the agent. */}
        <div className="mt-5">
          <div className="group/head flex items-center gap-1 pr-1">
            <button
              onClick={toggleAgent}
              aria-expanded={agentOpen}
              aria-controls="agent-conversations"
              className="flex items-center gap-1 rounded-md px-2.5 py-1 text-[13px] font-medium text-slate-600 transition hover:text-slate-900"
            >
              Conversations
              <IconChevronDown className={`h-3.5 w-3.5 transition-transform duration-200 ${agentOpen ? "" : "-rotate-90"}`} />
            </button>
            <button
              onClick={() => {
                ws.selectConversation(null);
                navigate();
              }}
              disabled={ws.chatBusy}
              aria-label="New chat"
              title="New chat"
              className="ml-auto flex h-6 w-6 items-center justify-center rounded-md text-slate-500 transition hover:bg-black/[0.06] hover:text-slate-800 disabled:opacity-40"
            >
              <IconPlus className="h-4 w-4" />
            </button>
          </div>
          {agentOpen && (
            <ul id="agent-conversations" className="mt-0.5 space-y-px" aria-label="Conversations">
              {ws.conversations === null && <li className="px-2.5 py-1.5 text-[13px] text-slate-400">Loading…</li>}
              {ws.conversations?.length === 0 && <li className="px-2.5 py-1.5 text-[13px] text-slate-400">No chats yet</li>}
              {ws.conversations && ws.conversations.length > 0 && shown.length === 0 && (
                <li className="px-2.5 py-1.5 text-[13px] text-slate-400">No chats match “{query}”</li>
              )}
              {shown.map((c) => (
                <ConversationRow
                  key={c.id}
                  c={c}
                  active={onChat && ws.selection.id === c.id}
                  disabled={ws.chatBusy}
                  onOpen={() => {
                    ws.selectConversation(c.id);
                    navigate();
                  }}
                />
              ))}
            </ul>
          )}
        </div>
      </div>

      {/* User */}
      <div className="shrink-0 border-t border-line p-2">
        <Menu
          label="Account"
          direction="up"
          className="relative w-full"
          menuClassName="w-full"
          triggerClassName="flex w-full items-center gap-2.5 rounded-lg px-2 py-1.5 text-left transition hover:bg-black/[0.045]"
          trigger={
            <>
              <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-slate-800 text-[12px] font-semibold text-white" aria-hidden="true">
                {name.slice(0, 1).toUpperCase()}
              </span>
              <span className="min-w-0 flex-1 leading-tight">
                <span className="block truncate text-[13px] font-medium text-slate-800">{name}</span>
                <span className="block truncate text-[11.5px] text-slate-500">Chief of Staff{me.role === "admin" ? " · Admin" : ""}</span>
              </span>
              <IconChevronDown className="h-4 w-4 shrink-0 text-slate-400" />
            </>
          }
          items={[
            { label: me.email, note: true },
            { label: "Settings", icon: <IconSettings className="h-4 w-4" />, onSelect: () => {
                router.push("/app/settings");
                navigate();
              },
            },
            // Administration opens in the browser's admin console (not in the desktop app).
            ...(me.role === "admin" && me.client !== "desktop" && !inDesktopApp()
              ? [
                  {
                    label: "Administration",
                    icon: <IconSettings className="h-4 w-4" />,
                    onSelect: () => {
                      router.push("/app/admin");
                      navigate();
                    },
                  },
                ]
              : []),
            me.client === "desktop"
              ? { label: "Signed in on this computer", note: true, icon: <IconLaptop className="h-4 w-4" /> }
              : { label: "Sign out", icon: <IconLogout className="h-4 w-4" />, onSelect: onLogout },
          ]}
        />
      </div>
    </div>
  );
}
